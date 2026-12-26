"""The gateway from the phone's side: signing in, asking, and what goes wrong.

Apple, Azure and Claude are fakes. What the app reads (paths, statuses, error
types and the fixed first words of messages) is checked against the contract
the iPhone apps are built on.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import ANTHROPIC_ACCESS, FULL_ENV, sse
from fake_apple import DEVELOPMENT, FakeApple, Phone

from service import attest, gateway, messages, traces
from service.app import app
from service.settings import Settings
from service.storage import MemoryStore, StoreError

pytestmark = pytest.mark.anyio

PLAY, OTHER = "ABCDE12345.com.example.play", "ABCDE12345.com.example.other"
MESSAGES = "/ai-gateway/anthropic/v1/messages"
MARKER = "MARKER-TEXT-7f3a"
SETTINGS = {
    **FULL_ENV,
    "GATEWAY_APPS": json.dumps(
        {
            "play": {"app_id": PLAY, "models": ["play-planner"], "trace_experiment": "4242"},
            "other": {"app_id": OTHER, "models": ["other-ask"]},
        }
    ),
    "ANTHROPIC_MODEL": "claude-haiku-5-5",
    "SPEND_STORAGE_ACCOUNT": "teststorage",
    "SPEND_TABLE": "spend",
}

START = {
    "type": "message_start",
    "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "content": [],
        "model": "claude-haiku-5-5", "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 1},
    },
}  # fmt: skip
TEXT = {
    "type": "content_block_delta", "index": 0,
    # The second character here splits lines in some readers. It must survive.
    "delta": {"type": "text_delta", "text": f"{MARKER}\u2028caf\u00e9"},
}  # fmt: skip
DELTA = {
    "type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 400},
}  # fmt: skip
STOP = {"type": "message_stop"}
WHOLE = sse(START, {"type": "ping"}, TEXT, DELTA, STOP)
COST = 100 + 200  # 1,000 tokens in at $0.10 and 400 out at $0.50 per million


class Pieces(httpx.AsyncByteStream):
    """A reply that arrives in pieces, and can break or stall."""

    def __init__(self, *pieces: bytes | Exception | float) -> None:
        self.pieces = pieces
        self.closed = False

    async def __aiter__(self):
        for piece in self.pieces:
            if isinstance(piece, Exception):
                raise piece
            if isinstance(piece, float):
                await asyncio.sleep(piece)
            else:
                yield piece

    async def aclose(self) -> None:
        self.closed = True


def stream(*pieces) -> httpx.Response:
    return httpx.Response(
        200,
        stream=Pieces(*pieces),
        headers={"content-type": "text/event-stream; charset=utf-8", "request-id": "req_1"},
    )


class FakeTraces:
    def __init__(self) -> None:
        self.written: list[tuple[str, dict]] = []
        self.fail = False

    async def write(self, experiment, record, start_ns, end_ns) -> None:
        if self.fail:
            raise RuntimeError(MARKER)
        assert start_ns < end_ns
        self.written.append((experiment, record))


class World:
    def __init__(self, fakes, apple, **options) -> None:
        self.fakes = fakes
        self.apple = apple
        self.clock = apple.now
        self.store = MemoryStore()
        self.traces = FakeTraces()
        settings = Settings.from_env({**os.environ, **options.pop("settings", {})})
        assert settings is not None
        self.gateway = gateway.Gateway(
            settings, fakes.client(), self.store, self.traces, lambda: self.clock, **options
        )
        app.state.gateway = self.gateway
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="https://gateway.test"
        )
        fakes.reply("anthropic_call", stream(WHOLE))

    async def challenge(self, phone) -> tuple[str, bytes]:
        reply = await self.http.post("/attest/challenge", json={"key_id": phone.key_id})
        assert reply.status_code == 200, reply.text
        assert reply.json()["expires_in"] == 300
        return reply.json()["challenge"], base64.b64decode(reply.json()["challenge"])

    async def register(self, phone, **change) -> httpx.Response:
        text, raw = await self.challenge(phone)
        blob = phone.attest(raw, **change)
        return await self.http.post("/attest/register", json={
            "key_id": phone.key_id, "attestation": base64.b64encode(blob).decode(),
            "challenge": text,
        })  # fmt: skip

    async def session(self, phone, **change) -> httpx.Response:
        text, raw = await self.challenge(phone)
        blob = phone.sign(raw, **change)
        return await self.http.post("/session", json={
            "key_id": phone.key_id, "assertion": base64.b64encode(blob).decode(),
            "challenge": text,
        })  # fmt: skip

    async def signed_in(self, app_id: str = PLAY) -> tuple[Phone, str]:
        phone = Phone(self.apple, app_id)
        assert (await self.register(phone)).status_code == 204
        reply = await self.session(phone)
        assert reply.status_code == 200
        assert reply.json()["expires_in"] == 900
        return phone, reply.json()["token"]

    async def ask(self, token: str, headers=None, **change) -> httpx.Response:
        return await self.http.post(MESSAGES, json=body(**change), headers={
            "Authorization": f"Bearer {token}", "X-Gateway-Feature": "planner",
            "User-Agent": "ClaudeForFoundationModels/0.2.3 (com.example.play/1.4; Swift/6.3; iOS/27.0.0)", **(headers or {}),
        })  # fmt: skip

    def spent(self) -> int:
        """This day's spending of the one phone in the test."""
        return next(
            (r["spent"] for (p, k), (r, _) in self.store.rows.items()
             if p == "spend" and k.startswith("app_")), 0,
        )  # fmt: skip

    def row(self, phone) -> dict:
        return self.store.rows[("install", base64.b64decode(phone.key_id).hex())][0]

    async def quiet(self) -> None:
        while self.gateway._tasks:
            await asyncio.wait(set(self.gateway._tasks))


def body(**change) -> dict:
    made = {
        "model": "play-planner", "max_tokens": 16_000, "stream": True,
        "system": "Be brief.", "messages": [{"role": "user", "content": MARKER}],
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": {}}},
        "cache_control": {"type": "ephemeral"},
    }  # fmt: skip
    made.update(change)
    return {name: value for name, value in made.items() if value is not ...}


@pytest.fixture(scope="module")
def apple() -> FakeApple:
    return FakeApple(datetime.now(UTC))


@pytest.fixture
def make(world, apple, monkeypatch):
    monkeypatch.setattr(attest, "ROOT", apple.root)
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    yield lambda **options: World(world, apple, **options)
    app.state.gateway = None


@pytest.fixture
def w(make) -> World:
    return make()


def problem(reply: httpx.Response, status: int, kind: str, start: str = "") -> None:
    assert reply.status_code == status, reply.text
    data = reply.json()
    assert data["type"] == "error"
    assert data["error"]["type"] == kind
    assert data["error"]["message"].startswith(start)
    if not start:
        assert not data["error"]["message"].startswith("gateway_")


# --------------------------------------------------------------- a good call


async def test_a_call_from_start_to_finish(w):
    _, token = await w.signed_in()
    reply = await w.ask(token)
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/event-stream")
    assert reply.content == WHOLE  # byte for byte
    sent = w.fakes.requests_to("anthropic_call")[0]
    assert sent.headers["authorization"] == f"Bearer {ANTHROPIC_ACCESS}"
    assert token not in str(sent.headers)
    # Only the model name differs from what the app sent.
    assert json.loads(sent.content) == body(model="claude-haiku-5-5")
    assert w.spent() == COST
    [(experiment, record)] = w.traces.written
    assert experiment == "4242"
    assert record["outcome"] == "ok"
    assert record["feature"] == "planner"
    assert record["app_version"] == "1.4"
    assert (record["input_tokens"], record["output_tokens"]) == (1000, 400)
    assert record["cost_micros"] == COST


async def test_a_reply_in_tiny_pieces_and_with_windows_line_ends(w):
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", stream(*(WHOLE[i : i + 1] for i in range(len(WHOLE)))))
    assert (await w.ask(token)).content == WHOLE
    w.fakes.reply("anthropic_call", stream(WHOLE.replace(b"\n", b"\r\n")))
    assert (await w.ask(token)).content == WHOLE


async def test_tokens_are_fetched_once_and_reused(w):
    _, token = await w.signed_in()
    for _ in range(3):
        w.fakes.reply("anthropic_call", stream(WHOLE))
        assert (await w.ask(token)).status_code == 200
    assert len(w.fakes.requests_to("anthropic_exchange")) == 1
    assert len(w.fakes.requests_to("identity")) == 1


async def test_status_shows_spending(w):
    _, token = await w.signed_in()
    await w.ask(token)
    reply = await w.http.get("/status", headers={"Authorization": f"Bearer {token}"})
    assert reply.json() == {
        "day": {"spent_usd": COST / 1e6, "limit_usd": 1.0},
        "month": {"spent_usd": COST / 1e6, "limit_usd": 10.0},
    }
    problem(await w.http.get("/status"), 401, "authentication_error")


async def test_no_text_and_no_token_in_logs_traces_or_storage(w, caplog):
    caplog.set_level(logging.DEBUG)
    phone, token = await w.signed_in()
    await w.ask(token)
    w.fakes.reply("anthropic_call", httpx.Response(400, json={
        "type": "error", "error": {"type": "invalid_request_error", "message": MARKER}}))  # fmt: skip
    refused = await w.ask(token, headers={"X-Gateway-Feature": MARKER, "User-Agent": MARKER})
    assert MARKER not in refused.text
    w.fakes.reply("anthropic_call", stream(sse(START, TEXT)))
    await w.ask(token)
    w.fakes.reply("anthropic_call", stream(WHOLE))
    w.traces.fail = True  # its error text holds the marker
    await w.ask(token)
    await w.ask(token, **{MARKER: 1})
    await w.quiet()
    ours = [r.getMessage() for r in caplog.records if r.name == "gateway"]
    assert len(ours) >= 5
    kept = "\n".join(r.getMessage() for r in caplog.records if r.name != "asyncio")
    kept += json.dumps(w.traces.written) + json.dumps([r for r, _ in w.store.rows.values()])
    for secret in (MARKER, token.split(".")[1], ANTHROPIC_ACCESS, w.fakes.identity_token):
        assert secret not in kept
    assert "phone" not in kept.replace("phone_left", "")
    assert w.row(phone)["token_hash"]


def _lab(**error) -> dict:
    return {"type": "error", "error": {"type": "api_error", "message": MARKER, **error}}


@pytest.mark.parametrize("reply", [
    httpx.Response(400, json=_lab(type=MARKER), headers={"request-id": MARKER}),
    httpx.Response(429, json=_lab(type="rate_limit_error", details={"error_code": MARKER})),
    httpx.Response(200, text=MARKER, headers={"request-id": f"req_{MARKER}"}),
    stream(sse(START, TEXT, _lab(type=MARKER))),
    stream(sse(START, TEXT, {**DELTA, "delta": {"stop_reason": f"{MARKER} words"}}, STOP)),
    stream(sse({**START, "message": {**START["message"], "model": f"claude-{MARKER}"}}, DELTA, STOP)),
    stream(sse(START), f'data: {{"text": "{MARKER}'.encode() + b"\n\n"),
    stream(sse(START), b"data: " + b"[" * 200_000 + b"\n\n"),
    stream(sse(START, TEXT), httpx.ReadError(MARKER)),
    stream(sse(START, TEXT), RuntimeError(MARKER)),
    stream(RuntimeError(MARKER)),
])  # fmt: skip
async def test_words_we_do_not_know_are_never_written_down(w, caplog, reply):
    caplog.set_level(logging.DEBUG)
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", reply)
    await w.ask(token, headers={"X-Gateway-Feature": MARKER, "User-Agent": f"A/1 ({MARKER}/{MARKER}; x)"})
    await w.quiet()
    kept = "\n".join(r.getMessage() + str(r.exc_info) for r in caplog.records)
    kept += json.dumps(w.traces.written) + json.dumps([r for r, _ in w.store.rows.values()])
    assert MARKER not in kept


@pytest.mark.parametrize("name", ["uvicorn.error", "asyncio"])
def test_the_servers_own_log_keeps_the_name_of_a_failure_only(name, caplog):
    try:
        raise RuntimeError(MARKER)
    except RuntimeError as exc:
        logging.getLogger(name).error("Task failed: %r", exc, exc_info=exc)
    assert MARKER not in caplog.text
    assert "RuntimeError" in caplog.text


# ----------------------------------------------------------------- signing in


async def test_a_debug_build_and_a_strange_app_are_refused(w):
    problem(await w.register(Phone(w.apple, PLAY), environment=DEVELOPMENT), 400, "invalid_request_error")
    problem(await w.register(Phone(w.apple, PLAY), category=3), 400, "invalid_request_error")
    stranger = Phone(w.apple, "ABCDE12345.com.example.stranger")
    problem(await w.register(stranger), 400, "invalid_request_error")
    assert not w.store.rows


async def test_an_unknown_key_is_told_to_register(w):
    reply = await w.session(Phone(w.apple, PLAY))
    problem(reply, 401, "authentication_error", "gateway_unknown_key")


async def test_a_challenge_works_once_only_for_its_key_and_for_five_minutes(w):
    phone, _ = await w.signed_in()
    text, raw = await w.challenge(phone)
    send = {"key_id": phone.key_id, "challenge": text}
    send["assertion"] = base64.b64encode(phone.sign(raw)).decode()
    assert (await w.http.post("/session", json=send)).status_code == 200
    problem(await w.http.post("/session", json=send), 401, "authentication_error")

    text, raw = await w.challenge(Phone(w.apple, PLAY))  # somebody else's
    send = {"key_id": phone.key_id, "challenge": text}
    send["assertion"] = base64.b64encode(phone.sign(raw)).decode()
    problem(await w.http.post("/session", json=send), 401, "authentication_error")

    text, raw = await w.challenge(phone)
    w.clock += timedelta(seconds=301)
    send |= {"challenge": text, "assertion": base64.b64encode(phone.sign(raw)).decode()}
    problem(await w.http.post("/session", json=send), 401, "authentication_error")


async def test_an_old_counter_is_refused(w):
    phone, _ = await w.signed_in()
    problem(await w.session(phone, counter=1), 401, "authentication_error")


async def test_a_token_ends_and_a_new_one_replaces_it(w):
    phone, first = await w.signed_in()
    second = (await w.session(phone)).json()["token"]
    problem(await w.ask(first), 401, "authentication_error")
    assert (await w.ask(second)).status_code == 200
    w.clock += timedelta(seconds=901)
    problem(await w.ask(second), 401, "authentication_error")


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer x", "Bearer " + "0" * 64 + "." + "a" * 43])
async def test_a_wrong_token_is_refused_before_anything_is_spent(w, header):
    reply = await w.http.post(MESSAGES, json=body(), headers={"Authorization": header})
    problem(reply, 401, "authentication_error")
    assert not w.fakes.seen


async def test_a_revoked_phone_is_stopped_at_once_and_stays_stopped(w):
    phone, token = await w.signed_in()
    w.row(phone)["revoked"] = True
    problem(await w.ask(token), 403, "permission_error", "gateway_revoked")
    problem(await w.session(phone), 403, "permission_error", "gateway_revoked")
    problem(await w.register(phone), 403, "permission_error", "gateway_revoked")
    assert w.row(phone)["revoked"] is True


async def test_registering_twice_changes_nothing(w):
    phone, token = await w.signed_in()
    before = dict(w.row(phone))
    assert (await w.register(phone)).status_code == 204
    assert w.row(phone) == before
    assert (await w.ask(token)).status_code == 200


async def test_new_phones_are_limited_each_day(make):
    w = make(settings={"NEW_INSTALLS_PER_DAY": "2"})
    await w.signed_in()
    await w.signed_in()
    problem(await w.register(Phone(w.apple, PLAY)), 429, "rate_limit_error")
    assert (await w.register(Phone(w.apple, OTHER))).status_code == 204  # another app
    # The certificate's dates allow three days.
    w.clock += timedelta(days=1)
    assert (await w.register(Phone(w.apple, PLAY))).status_code == 204


async def test_guessing_is_slowed_down(w):
    seen = [
        (await w.http.post("/attest/challenge", json={}, headers={"X-Forwarded-For": "1.2.3.4"}))
        for _ in range(31)
    ]
    assert [r.status_code for r in seen] == [200] * 30 + [429]
    problem(seen[-1], 429, "rate_limit_error")
    # The caller cannot pick a new address: the last one is the platform's.
    made_up = {"X-Forwarded-For": "9.9.9.9, 1.2.3.4"}
    assert (await w.http.post("/attest/challenge", headers=made_up)).status_code == 429
    other = {"X-Forwarded-For": "5.6.7.8"}
    assert (await w.http.post("/attest/challenge", headers=other)).status_code == 200


async def test_strangers_cannot_lock_out_a_phone_that_is_signed_in(w):
    _, token = await w.signed_in()
    for number in range(12):
        address = {"X-Forwarded-For": f"10.0.0.{number}"}
        for _ in range(30):
            await w.http.post("/attest/challenge", json={}, headers=address)
        for _ in range(60):
            await w.http.get("/status", headers=address)
    mine = {"X-Forwarded-For": "5.6.7.8"}
    assert (await w.http.post("/attest/challenge", json={}, headers=mine)).status_code == 200
    assert (await w.ask(token, headers=mine)).status_code == 200


async def test_one_install_is_limited_whatever_its_address(w):
    _, token = await w.signed_in()
    seen = [
        (await w.http.get("/status", headers={
            "Authorization": f"Bearer {token}", "X-Forwarded-For": f"10.0.0.{number}"})).status_code
        for number in range(61)
    ]  # fmt: skip
    assert seen == [200] * 60 + [429]


@pytest.mark.parametrize("raw", [b"[]", b"{", b'"x"', b"[" * 60_000])
async def test_odd_sign_in_bodies(w, raw):
    for path in ("/attest/challenge", "/attest/register", "/session"):
        problem(await w.http.post(path, content=raw), 400, "invalid_request_error")


async def test_wrong_kinds_of_values_never_crash(w):
    for value in (None, 5, [], {}, "", "é", "A" * 12_000):
        fields = dict.fromkeys(("key_id", "attestation", "assertion", "challenge"), value)
        assert (await w.http.post("/attest/register", json=fields)).status_code == 400
        assert (await w.http.post("/session", json=fields)).status_code == 401
    problem(await w.http.post("/session", content=b"x" * 70_000), 413, "request_too_large")


# ------------------------------------------------------------- what is refused


def lines(caplog, event="refused") -> list[dict]:
    ours = [json.loads(r.getMessage()) for r in caplog.records if r.name == "gateway"]
    return [line for line in ours if line["event"] == event]


async def test_a_refusal_says_why_in_the_log_and_not_to_the_phone(w, caplog):
    caplog.set_level(logging.INFO)
    phone, first = await w.signed_in()
    token = (await w.session(phone)).json()["token"]
    seen = [
        ("call", "no_session", await w.ask("x")),
        ("call", "session_replaced", await w.ask(first)),
        ("call", "unknown_install", await w.ask("0" * 64 + "." + "a" * 43)),
        ("call", "model_not_allowed", await w.ask(token, model=MARKER)),
        ("call", "stream must be true", await w.ask(token, stream=False)),
        ("session", "unknown_key", await w.session(Phone(w.apple, PLAY))),
        ("session", "challenge", await w.http.post("/session", json={"key_id": phone.key_id})),
        ("register", "not_base64", await w.http.post("/attest/register", json={"key_id": MARKER})),
        ("challenge", "not_json", await w.http.post("/attest/challenge", content=MARKER)),
    ]
    w.clock += timedelta(seconds=901)
    seen.append(("status", "session_over", await w.http.get(
        "/status", headers={"Authorization": f"Bearer {token}"})))  # fmt: skip
    w.row(phone)["revoked"] = True
    seen.append(("call", "revoked", await w.ask(token)))
    written = lines(caplog)
    assert [(x["step"], x["reason"]) for x in written] == [(s, r) for s, r, _ in seen]
    for line, (_, reason, reply) in zip(written, seen, strict=True):
        assert line["request_id"] == reply.headers["X-Request-Id"] == reply.json()["request_id"]
        assert line["status"] == reply.status_code
        assert "_" not in reason or reason not in reply.text.replace("gateway_unknown_key", "")
    # The app is named once the token has said which it is.
    assert [x.get("app") for x in written[:5]] == [None, None, None, "play", "play"]
    assert written[0]["app_version"] == "1.4"
    assert MARKER not in caplog.text and token.split(".")[1] not in caplog.text
    assert not {"install", "address"} & set().union(*written)


async def test_a_flood_of_refusals_does_not_fill_the_log(w, caplog):
    caplog.set_level(logging.INFO)
    for number in range(40):
        await w.http.get("/status", headers={"X-Forwarded-For": f"10.0.0.{number}"})
    assert len(lines(caplog)) == 10
    # Another reason still gets its lines, and so does the next minute.
    await w.http.post("/session", content=b"[]")
    w.clock += timedelta(minutes=1)
    await w.http.get("/status")
    assert [x["reason"] for x in lines(caplog)[10:]] == ["not_json", "no_session"]


async def test_a_call_that_was_logged_is_not_logged_as_refused_too(w, caplog):
    caplog.set_level(logging.INFO)
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", httpx.Response(529, json=_lab(type="overloaded_error")))
    await w.ask(token)
    await w.quiet()
    assert len(lines(caplog, "call")) == 1 and not lines(caplog)


@pytest.mark.parametrize(
    "change",
    [
        {"stream": False}, {"stream": ...}, {"max_tokens": ...}, {"max_tokens": 0},
        {"max_tokens": 16_001}, {"max_tokens": True}, {"messages": []}, {"messages": "hi"},
        {"messages": ["hi"]}, {"model": 5},
        {"fallbacks": [{"model": "claude-opus-5-6"}]}, {"speed": "fast"},
        {"inference_geo": "us"}, {"service_tier": "auto"}, {"metadata": {}},
        {"tools": [{"type": "web_search_20250305", "name": "web_search"}]}, {"tools": "x"},
        {"messages": [{"role": "user", "content": [{"type": "document"}]}]},
        {"messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "url", "url": "https://x.test"}}]}]},
        {"system": [{"type": "document"}]},
    ],
)  # fmt: skip
async def test_requests_that_are_refused_before_spending(w, change):
    _, token = await w.signed_in()
    problem(await w.ask(token, **change), 400, "invalid_request_error")
    assert not w.fakes.requests_to("anthropic_call")
    assert w.spent() == 0


async def test_an_app_can_only_use_its_own_models(w):
    _, token = await w.signed_in()
    problem(await w.ask(token, model="other-ask"), 404, "not_found_error")
    problem(await w.ask(token, model="claude-opus-5-6"), 404, "not_found_error")


async def test_a_body_that_is_too_large(make):
    w = make(settings={"MAX_BODY_BYTES": "2000"})
    _, token = await w.signed_in()
    problem(await w.ask(token, system="x" * 3000), 413, "request_too_large")


def test_pictures_and_tools_the_apps_send_are_accepted():
    picture = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "A" * 9000}}
    raw = json.dumps(body(
        messages=[{"role": "user", "content": [picture, {"type": "text", "text": "x"}]},
                  {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "n", "input": {}}]},
                  {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [picture]}]}],
        tools=[{"name": "n", "input_schema": {}}],
    )).encode()  # fmt: skip
    sent, tokens = messages.check(raw, 16_000).ready("claude-haiku-5-5")
    assert tokens == len(sent) - 18_000 + 10_000 + 2_000


@pytest.mark.parametrize("raw", [
    json.dumps(body(system="\u4e2d" * 5000), ensure_ascii=False).encode("utf-16"),
    json.dumps(body()).replace('"schema": {}', '"schema": [' + ",".join(["9e14"] * 5000) + "]").encode(),
])  # fmt: skip
def test_the_price_is_for_what_is_sent_not_for_what_arrived(raw):
    sent, tokens = messages.check(raw, 16_000).ready("claude-haiku-5-5")
    assert len(sent) > len(raw)
    assert tokens == len(sent) + 2_000


def test_a_picture_with_escaped_slashes_costs_no_more():
    def tokens(slash: str) -> int:
        picture = {"type": "image", "source": {"type": "base64", "data": "AAA/" * 9000}}
        raw = json.dumps(body(messages=[{"role": "user", "content": [picture]}]))
        return messages.check(raw.replace("AAA/", "AAA" + slash).encode(), 16_000).ready("m")[1]

    assert tokens("\\/") == tokens("/")


@pytest.mark.parametrize("value", ["1e20", "-1e15", "1e-300", "1e999", "NaN", "Infinity", '"\\ud800"'])
async def test_values_that_could_hide_their_size_are_refused(w, value):
    _, token = await w.signed_in()
    raw = json.dumps(body()).replace('"schema": {}', f'"schema": {value}')
    reply = await w.http.post(MESSAGES, content=raw, headers={"Authorization": f"Bearer {token}"})
    problem(reply, 400, "invalid_request_error")
    assert w.spent() == 0


async def test_the_limit_is_told_apart_from_a_busy_lab(make):
    w = make(settings={"INSTALL_DAY_USD": "0.001"})
    _, token = await w.signed_in()
    problem(await w.ask(token), 429, "rate_limit_error", "gateway_cap_reached")
    assert not w.fakes.requests_to("anthropic_call")


# ------------------------------------------------------------ when Claude fails


def lab_error(status: int, kind: str, code: str | None = None, **headers) -> httpx.Response:
    error = {"type": kind, "message": "from the lab"}
    if code:
        error["details"] = {"error_code": code}
    return httpx.Response(status, json={"type": "error", "error": error}, headers=headers)


@pytest.mark.parametrize(
    ("reply", "status", "kind", "start", "charged"),
    [
        (lab_error(429, "rate_limit_error"), 429, "rate_limit_error", "", False),
        (lab_error(529, "overloaded_error"), 529, "overloaded_error", "", False),
        (lab_error(429, "rate_limit_error", "enforced_spend_limit_reached"),
         502, "api_error", "gateway_unavailable", False),
        (lab_error(400, "invalid_request_error"), 400, "invalid_request_error", "", False),
        (lab_error(401, "authentication_error"), 502, "api_error", "gateway_unavailable", False),
        (lab_error(403, "permission_error"), 502, "api_error", "gateway_unavailable", False),
        (lab_error(404, "not_found_error"), 502, "api_error", "gateway_unavailable", False),
        (lab_error(500, "api_error"), 502, "api_error", "gateway_unavailable", True),
        (httpx.Response(503, text="<html>"), 502, "api_error", "gateway_unavailable", True),
        (httpx.ConnectError("x"), 502, "api_error", "gateway_unavailable", False),
        (httpx.ReadTimeout("x"), 502, "api_error", "gateway_unavailable", True),
        (httpx.Response(200, json={}), 502, "api_error", "gateway_unavailable", True),
        (stream(), 502, "api_error", "gateway_unavailable", True),
        (stream(b"data: {nonsense\n\n"), 502, "api_error", "gateway_unavailable", True),
        (stream(httpx.ReadError("x")), 502, "api_error", "gateway_unavailable", True),
        (stream(sse({"type": "error", "error": {"type": "overloaded_error", "message": "x"}})),
         529, "overloaded_error", "", True),
    ],
)  # fmt: skip
async def test_a_failure_before_the_answer(w, reply, status, kind, start, charged):
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", reply)
    problem(await w.ask(token), status, kind, start)
    await w.quiet()
    assert (w.spent() > 0) is charged
    assert len(w.fakes.requests_to("anthropic_call")) == 1  # never sent twice
    assert w.traces.written[0][1]["outcome"] != "ok"


async def test_retry_after_is_passed_on_and_a_refused_token_is_dropped(w):
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", lab_error(429, "rate_limit_error", **{"retry-after": "7"}))
    assert (await w.ask(token)).headers["retry-after"] == "7"
    w.fakes.reply("anthropic_call", lab_error(401, "authentication_error"))
    await w.ask(token)
    await w.ask(token)
    assert len(w.fakes.requests_to("anthropic_exchange")) == 2


async def test_no_sign_in_at_the_lab_costs_nothing(w):
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_exchange", lab_error(400, "invalid_request_error"))
    problem(await w.ask(token), 503, "api_error", "gateway_unavailable")
    assert w.spent() == 0


@pytest.mark.parametrize(
    "ending",
    [
        (),
        (httpx.ReadError("x"),),
        (httpx.RemoteProtocolError("x"),),
        (b'data: {"type": "content_block_de',),
        (b"data: {broken}\n\n",),
        (sse({"type": "error", "error": {"type": "overloaded_error", "message": MARKER}}),),
    ],
)
async def test_an_answer_cut_short_says_so_and_stays_charged(w, ending):
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", stream(sse(START, TEXT), *ending))
    reply = await w.ask(token)
    assert reply.status_code == 200
    whole, last = reply.content[: len(sse(START, TEXT))], reply.content[len(sse(START, TEXT)) :]
    assert whole == sse(START, TEXT)
    assert last.startswith(b"event: error\ndata: ") and last.endswith(b"\n\n")
    error = json.loads(last.split(b"data: ")[1])
    assert error["type"] == "error"
    assert error["error"]["message"].startswith("gateway_stream_cut")
    assert MARKER not in last.decode()
    [(_, record)] = w.traces.written
    assert w.spent() == record["reserved_micros"] == record["cost_micros"]
    assert record["outcome"] != "ok"


async def test_a_lab_that_stalls_is_ended_before_azure_does(make):
    w = make(call_seconds=0.3)
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", stream(sse(START), 5.0, WHOLE))
    assert b"gateway_stream_cut" in (await w.ask(token)).content
    w.fakes.reply("anthropic_call", stream(5.0, WHOLE))
    problem(await w.ask(token), 504, "api_error", "gateway_unavailable")


async def test_an_answer_with_no_final_count_stays_charged(w):
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", stream(sse(START, TEXT, STOP)))
    assert (await w.ask(token)).content == sse(START, TEXT, STOP)
    assert w.spent() == w.traces.written[0][1]["reserved_micros"]


# ------------------------------------------------------- phones, stores, traces


async def drive(w, token, *, leave_after: int):
    """Speak to the app directly, and hang up after some pieces."""
    raw = json.dumps(body()).encode()
    sent: list[bytes] = []
    gone = asyncio.Event()
    asked = False

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message.get("body"):
            sent.append(message["body"])
            if len(sent) >= leave_after:
                gone.set()
                await asyncio.sleep(0.05)

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "POST", "path": MESSAGES, "raw_path": MESSAGES.encode(), "query_string": b"",
        "root_path": "", "scheme": "https", "client": ("1.1.1.1", 1), "server": ("x", 443),
        "headers": [(b"authorization", f"Bearer {token}".encode())],
    }  # fmt: skip
    await asyncio.wait_for(app(scope, receive, send), 5)
    return sent


async def test_a_phone_that_hangs_up_stays_charged_and_the_call_is_closed(w):
    _, token = await w.signed_in()
    reply = stream(sse(START), sse(TEXT), 30.0, sse(DELTA, STOP))
    pieces = reply.stream
    w.fakes.reply("anthropic_call", reply)
    await drive(w, token, leave_after=2)
    await w.quiet()
    assert pieces.closed
    [(_, record)] = w.traces.written
    assert record["outcome"] == "phone_left"
    assert w.spent() == record["reserved_micros"]


async def test_a_phone_that_hangs_up_on_the_last_event_pays_the_real_price(w):
    _, token = await w.signed_in()
    await drive(w, token, leave_after=5)
    await w.quiet()
    assert w.spent() == COST


async def test_a_final_count_is_used_even_when_the_end_is_missing(w):
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", stream(sse(START, TEXT, DELTA)))
    assert b"gateway_stream_cut" in (await w.ask(token)).content
    assert w.spent() == COST
    assert w.traces.written[0][1]["cost_micros"] == COST


async def test_leaving_while_the_price_is_being_written(w, monkeypatch):
    _, token = await w.signed_in()
    settle = w.gateway.ledger.settle

    async def slow(*args):
        await asyncio.sleep(0.1)
        await settle(*args)

    monkeypatch.setattr(w.gateway.ledger, "settle", slow)
    await drive(w, token, leave_after=4)
    await w.quiet()
    assert w.spent() == COST
    assert w.traces.written[0][1]["cost_micros"] == COST


async def test_a_prompt_that_cost_more_than_was_reserved_is_charged_in_full(w):
    _, token = await w.signed_in()
    start = json.loads(json.dumps(START))
    start["message"]["usage"]["input_tokens"] = 150_000
    w.fakes.reply("anthropic_call", stream(sse(start, TEXT)))
    await w.ask(token)
    assert w.spent() == 75_003  # 150,000 in and 1 out at the long-prompt price, rounded up


async def test_a_container_that_stops_ends_its_answers_properly(w, monkeypatch):
    monkeypatch.setattr(gateway, "STOP_SECONDS", 0.05)
    _, token = await w.signed_in()
    w.fakes.reply("anthropic_call", stream(sse(START), sse(TEXT), 30.0, sse(DELTA, STOP)))
    asking = asyncio.create_task(w.ask(token))
    await asyncio.sleep(0.1)
    w.gateway.stop()
    reply = await asyncio.wait_for(asking, 2)
    assert b"gateway_stream_cut" in reply.content
    assert w.traces.written[0][1]["outcome"] == "stopping"
    # One that has not begun to answer gets a plain refusal.
    w.fakes.reply("anthropic_call", stream(30.0, WHOLE))
    problem(await asyncio.wait_for(w.ask(token), 2), 504, "api_error", "gateway_unavailable")


async def test_a_phone_that_stops_reading_does_not_hold_up_the_stop(w, monkeypatch):
    monkeypatch.setattr(gateway, "STOP_SECONDS", 0.05)
    monkeypatch.setattr(gateway, "SEND_SECONDS", 0.05)
    _, token = await w.signed_in()
    pieces = iter([{"type": "http.request", "body": json.dumps(body()).encode(), "more_body": False}])
    never = asyncio.Event()

    async def receive():
        if (first := next(pieces, None)) is not None:
            return first
        await never.wait()

    async def send(message):
        if message["type"] == "http.response.body":
            await never.wait()

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
        "method": "POST", "path": MESSAGES, "raw_path": MESSAGES.encode(), "query_string": b"",
        "root_path": "", "scheme": "https", "client": ("1.1.1.1", 1), "server": ("x", 443),
        "headers": [(b"authorization", f"Bearer {token}".encode())],
    }  # fmt: skip
    asking = asyncio.create_task(app(scope, receive, send))
    await asyncio.sleep(0.1)
    assert not asking.done()
    w.gateway.stop()
    await asyncio.wait_for(asking, 2)
    assert len(w.traces.written) == 1


async def test_a_hanging_databricks_does_not_use_up_the_shared_threads(monkeypatch):
    stuck = threading.Event()

    class Tokens:
        async def azure(self, resource):
            return "t", 0

    writer = traces.MlflowTraces(Tokens())
    monkeypatch.setattr(writer, "_write", lambda *args: stuck.wait(5))
    monkeypatch.setenv("DATABRICKS_HOST", FULL_ENV.get("DATABRICKS_HOST", "https://adb-1.1.azuredatabricks.net"))
    tasks = [asyncio.create_task(writer.write("1", {}, 0, 1)) for _ in range(50)]
    try:
        await asyncio.sleep(0.05)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 1) == "free"
    finally:
        stuck.set()
        await asyncio.gather(*tasks)


async def test_a_reservation_that_was_written_but_not_confirmed_is_given_back(w, monkeypatch):
    monkeypatch.setattr(gateway, "SETTLE_AGAIN", (0.01, 0.01))
    _, token = await w.signed_in()
    commit, failures = w.store.commit, [StoreError, StoreError]

    async def lossy(partition, writes):
        # The first answer is lost after writing; the first refund fails outright.
        if len(failures) == 2:
            await commit(partition, writes)
        if failures:
            raise failures.pop()
        await commit(partition, writes)

    monkeypatch.setattr(w.store, "commit", lossy)
    problem(await w.ask(token), 503, "api_error", "gateway_unavailable")
    assert not w.fakes.requests_to("anthropic_call")
    await w.quiet()
    assert w.spent() == 0


async def test_a_broken_store_refuses_the_call(w, monkeypatch):
    monkeypatch.setattr(gateway, "SETTLE_AGAIN", (0.01,))
    _, token = await w.signed_in()

    async def fail(*args):
        raise StoreError

    monkeypatch.setattr(w.store, "commit", fail)
    problem(await w.ask(token), 503, "api_error", "gateway_unavailable")
    assert not w.fakes.requests_to("anthropic_call")


async def test_a_store_that_breaks_during_the_call_does_not_spoil_the_answer(w, monkeypatch):
    monkeypatch.setattr(gateway, "SETTLE_AGAIN", (0.01,))
    _, token = await w.signed_in()

    async def fail(*args):
        raise StoreError

    monkeypatch.setattr(w.gateway.ledger, "settle", fail)
    assert (await w.ask(token)).content == WHOLE
    assert w.spent() == w.traces.written[0][1]["reserved_micros"]


def test_only_listed_fields_become_tags(monkeypatch):
    sent = {}

    class Span:
        def end(self, **_):
            pass

    import mlflow

    monkeypatch.setattr(mlflow, "set_tracking_uri", lambda *_: None)
    monkeypatch.setattr(mlflow, "set_experiment", lambda **_: None)
    monkeypatch.setattr(mlflow, "flush_trace_async_logging", lambda: None)
    monkeypatch.setattr(mlflow, "start_span_no_context", lambda **given: sent.update(given) or Span())
    for name in ("DATABRICKS_HOST", "DATABRICKS_TOKEN", "MLFLOW_ENABLE_DB_SDK",
                 "MLFLOW_HTTP_REQUEST_TIMEOUT", "MLFLOW_HTTP_REQUEST_MAX_RETRIES"):  # fmt: skip
        monkeypatch.setenv(name, "1")
    record = traces.only_listed({
        "app": "play", "feature": "planner", "logical_model": "play-planner", "outcome": "ok",
        "model": "claude-haiku-5-5", "app_version": None, "install": "0a1b2c3d4e5f",
        "status": 200, "question": MARKER, "stop_reason": {"text": MARKER},
    })  # fmt: skip
    traces.MlflowTraces(None)._write("h", "t", "1", record, 1, 2)
    assert sent["tags"] == {
        "app": "play", "feature": "planner", "logical_model": "play-planner", "outcome": "ok",
        "model": "claude-haiku-5-5", "environment": "dev", "edition": "personal",
    }  # fmt: skip
    assert sent["metadata"] == {"mlflow.trace.user": "0a1b2c3d4e5f"}
    assert MARKER not in str(sent)


async def test_a_failed_trace_does_not_spoil_the_answer(w):
    _, token = await w.signed_in()
    w.traces.fail = True
    assert (await w.ask(token)).content == WHOLE


async def test_an_unexpected_error_is_answered_in_the_envelope(w, monkeypatch, caplog):
    async def fail(*args):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(w.gateway.signin, "caller", fail)
    reply = await w.ask("x")
    problem(reply, 500, "api_error", "gateway_unavailable")
    assert MARKER not in reply.text + caplog.text


# ------------------------------------------------------------- switched off


@pytest.mark.parametrize("path", ["/attest/challenge", "/attest/register", "/session", MESSAGES])
async def test_without_settings_the_paths_do_not_exist(path):
    app.state.gateway = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://gateway.test"
    ) as http:
        reply = await http.post(path)
        assert (reply.status_code, reply.json()) == (404, {"error": "not_found"})


async def test_a_wrong_setting_is_reported_by_name_in_the_log_only(monkeypatch, caplog):
    app.state.gateway = None
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("GATEWAY_APPS", MARKER)
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("SPEND_STORAGE_ACCOUNT", "teststorage")
    monkeypatch.setenv("SPEND_TABLE", "spend")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://gateway.test"
    ) as http:
        reply = await http.post("/session", json={})
    problem(reply, 503, "api_error", "gateway_unavailable")
    assert "GATEWAY_APPS" in caplog.text and "GATEWAY_APPS" not in reply.text
    assert MARKER not in caplog.text
