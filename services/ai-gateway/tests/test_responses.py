"""OpenAI's models, at OpenAI and in Foundry, seen from an app that speaks Claude's format.

The events are shaped like the ones in OpenAI's reference ("Streaming events").
"""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from conftest import OPENAI_ACCESS, sse
from test_gateway import (  # noqa: F401 - apple and make are fixtures
    MARKER,
    apple,
    body,
    make,
    problem,
    stream,
)

from service import gateway, messages, prices, providers, responses
from service.settings import Settings

pytestmark = pytest.mark.anyio

LUNA, MINI = "openai/gpt-6-luna", "foundry/gpt-5.4-mini"
CREATED = {
    "type": "response.created",
    "response": {"id": "resp_1", "status": "in_progress", "model": "gpt-6-luna-2026-09-01"},
}
USAGE = {
    "input_tokens": 3000,
    "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 500},
    "output_tokens": 400,
    "output_tokens_details": {"reasoning_tokens": 300},
    "total_tokens": 3400,
}
# 1,500 at $0.10, 500 written at $0.125, 1,000 cached at $0.01, 400 out at $0.50 per million
COST = 423  # 150 + 62.5 + 10 + 200, rounded up


def text(words: str, output: int = 1, content: int = 0) -> dict:
    return {"type": "response.output_text.delta", "output_index": output,
            "content_index": content, "item_id": "msg_1", "delta": words}  # fmt: skip


def ended(kind: str = "completed", **change) -> dict:
    return {
        "type": f"response.{kind}",
        "response": {"id": "resp_1", "status": kind, "usage": USAGE, **change},
    }


TEXT_DONE = {"type": "response.output_text.done", "output_index": 1, "content_index": 0}
WHOLE = sse(
    CREATED,
    {"type": "response.in_progress", "response": {}},
    {"type": "response.output_item.added", "output_index": 0, "item": {"type": "reasoning"}},
    {"type": "response.output_item.added", "output_index": 1, "item": {"type": "message"}},
    text(f"{MARKER}\u2028"),
    text("caf\u00e9"),
    TEXT_DONE,
    ended(),
)


@pytest.fixture
def ask(make):  # noqa: F811
    """A signed-in phone whose one feature is answered by the model asked for."""

    async def start(model: str = LUNA, reply: httpx.Response | None = None, **change):
        w = make(settings={"GATEWAY_MODELS": json.dumps({"play-planner": model})})
        where = "openai_call" if model.startswith("openai/") else "foundry_call"
        w.fakes.reply(where, reply or stream(WHOLE))
        _, token = await w.signed_in()
        answer = await w.ask(token, **change)
        await w.quiet()
        sent = [json.loads(r.content) for r in w.fakes.requests_to(where)]
        return w, answer, sent[0] if sent else None

    return start


def events(reply: httpx.Response) -> list[dict]:
    found = []
    for frame in reply.content.decode().strip("\n").split("\n\n"):
        name, data = frame.split("\n")
        event = json.loads(data.removeprefix("data: "))
        assert name == f"event: {event['type']}"
        found.append(event)
    return found


def ready(model: str = LUNA, **change) -> dict:
    checked = messages.check(json.dumps(body(**change)).encode(), 16_000)
    return json.loads(responses.ready(checked, model)[0])


# --------------------------------------------------------------- a good call


async def test_the_app_gets_claudes_events(ask):
    w, reply, sent = await ask()
    assert reply.status_code == 200
    start, block, one, two, stop, delta, end = events(reply)
    assert start["type"] == "message_start"
    assert start["message"]["model"] == "openai/gpt-6-luna-2026-09-01"
    assert start["message"]["role"] == "assistant"
    assert block == {
        "type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""},
    }  # fmt: skip
    assert one["delta"] == {"type": "text_delta", "text": f"{MARKER}\u2028"}
    assert two["delta"]["text"] == "caf\u00e9"
    assert stop == {"type": "content_block_stop", "index": 0}
    assert delta["delta"]["stop_reason"] == "end_turn"
    assert delta["usage"] == {
        "input_tokens": 1500, "cache_creation_input_tokens": 500,
        "cache_read_input_tokens": 1000, "output_tokens": 400,
    }  # fmt: skip
    assert end == {"type": "message_stop"}

    assert sent["model"] == "gpt-6-luna"
    assert sent["store"] is False and sent["stream"] is True
    assert sent["service_tier"] == "default"  # a faster one costs more
    assert sent["max_output_tokens"] == 16_000
    assert sent["reasoning"] == {"effort": "low"}
    assert sent["input"] == [
        {"role": "developer", "content": "Be brief."},
        {"role": "user", "content": [{"type": "input_text", "text": MARKER}]},
    ]
    assert w.spent() == COST
    [(_, record)] = w.traces.written
    assert (record["provider"], record["model"], record["outcome"]) == ("openai", LUNA, "ok")
    assert (record["input_tokens"], record["output_tokens"]) == (3000, 400)
    assert (record["cache_read_tokens"], record["cache_write_tokens"]) == (1000, 500)
    assert record["cost_micros"] == COST


async def test_each_lab_gets_its_own_token_and_counter(ask):
    w, _, _ = await ask()
    [call] = w.fakes.requests_to("openai_call")
    assert call.headers["authorization"] == f"Bearer {OPENAI_ACCESS}"
    assert not w.fakes.requests_to("anthropic_call")
    assert [k for p, k in w.store.rows if k.startswith("provider_openai_")]
    assert not [k for p, k in w.store.rows if k.startswith("provider_anthropic_")]


async def test_foundry_takes_the_azure_token_itself(ask):
    w, reply, sent = await ask(MINI)
    assert events(reply)[-1]["type"] == "message_stop"
    [call] = w.fakes.requests_to("foundry_call")
    assert call.headers["authorization"] == f"Bearer {w.fakes.identity_token}"
    assert "https://ai.azure.com" in [
        r.url.params["resource"] for r in w.fakes.requests_to("identity")
    ]
    assert not w.fakes.requests_to("openai_exchange")
    assert sent["model"] == "gpt-5.4-mini"
    assert "service_tier" not in sent
    assert w.traces.written[0][1]["provider"] == "foundry"


async def test_a_reply_in_tiny_pieces(ask):
    _, whole, _ = await ask()
    _, pieces, _ = await ask(reply=stream(*(WHOLE[i : i + 1] for i in range(len(WHOLE)))))
    assert pieces.content == whole.content


async def test_only_the_chosen_labs_are_warmed_up(make):  # noqa: F811
    w = make(settings={"ANTHROPIC_MODEL": LUNA})
    await w.gateway.warm()
    assert w.fakes.requests_to("openai_exchange")
    assert not w.fakes.requests_to("anthropic_exchange")


# --------------------------------------------------------------------- tools


def call_events(output: int, call_id: str, name: str, *pieces: str) -> list[dict]:
    item = {"type": "function_call", "id": f"fc_{output}", "call_id": call_id, "name": name}
    return [
        {"type": "response.output_item.added", "output_index": output, "item": {**item, "arguments": ""}},
        *({"type": "response.function_call_arguments.delta", "output_index": output, "delta": p}
          for p in pieces),
        {"type": "response.function_call_arguments.done", "output_index": output, "arguments": '{"a":1}'},
    ]  # fmt: skip


async def test_tool_calls_even_when_two_arrive_mixed(ask):
    a, b = call_events(1, "call_a", "find", '{"a"', ":1}"), call_events(2, "call_b", "list")
    mixed = [a[0], b[0], a[1], b[1], a[2], a[3]]
    _, reply, _ = await ask(reply=stream(sse(CREATED, *mixed, ended())))
    got = events(reply)
    assert got[1]["content_block"] == {"type": "tool_use", "id": "call_a", "name": "find", "input": {}}
    pieces: dict[int, str] = {0: "", 1: ""}
    for event in got:
        if event["type"] == "content_block_delta":
            pieces[event["index"]] += event["delta"]["partial_json"]
    # The second came without pieces: only its "done" event held the arguments.
    assert pieces == {0: '{"a":1}', 1: '{"a":1}'}
    assert [e["index"] for e in got if e["type"] == "content_block_stop"] == [1, 0]
    assert got[-2]["delta"]["stop_reason"] == "tool_use"


def test_a_conversation_with_tools_and_a_picture():
    picture = {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}
    sent = ready(
        system=[{"type": "text", "text": "One."}, {"type": "text", "text": "Two."}],
        messages=[
            {"role": "user", "content": [
                {"type": "text", "text": "Look"}, {"type": "image", "source": picture}]},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": MARKER, "signature": "x"},
                {"type": "text", "text": "I will look."},
                {"type": "tool_use", "id": "toolu_1", "name": "find", "input": {"q": "\u00e9"}}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_1", "content": "found", "is_error": True},
                {"type": "text", "text": "And?"}]},
        ],
        tools=[{"name": "find", "description": "Finds.", "input_schema": {"type": "object"}}],
        tool_choice={"type": "any"},
        output_config=...,
    )  # fmt: skip
    assert sent["input"] == [
        {"role": "developer", "content": "One.\n\nTwo."},
        {"role": "user", "content": [
            {"type": "input_text", "text": "Look"},
            {"type": "input_image", "image_url": "data:image/jpeg;base64,QUJD", "detail": "high"}]},
        {"role": "assistant", "content": "I will look."},
        {"type": "function_call", "call_id": "toolu_1", "name": "find", "arguments": '{"q": "\u00e9"}'},
        {"type": "function_call_output", "call_id": "toolu_1", "output": [
            {"type": "input_text", "text": "The tool failed."}, {"type": "input_text", "text": "found"}]},
        {"role": "user", "content": [{"type": "input_text", "text": "And?"}]},
    ]  # fmt: skip
    assert sent["tools"] == [
        {"type": "function", "name": "find", "description": "Finds.",
         "parameters": {"type": "object"}, "strict": False},
    ]  # fmt: skip
    assert sent["tool_choice"] == "required"
    assert "text" not in sent and "reasoning" not in sent


@pytest.mark.parametrize(("choice", "sent"), [
    ({"type": "auto"}, "auto"), ({"type": "none"}, "none"),
    ({"type": "tool", "name": "a"}, {"type": "function", "name": "a"}),
])  # fmt: skip
def test_tool_choice(choice, sent):
    assert ready(tools=[{"name": "a", "input_schema": {}}], tool_choice=choice)["tool_choice"] == sent


# ----------------------------------------------------------- answers in a form


def form(schema: dict) -> dict:
    return ready(output_config={"format": {"type": "json_schema", "schema": schema}})["text"]["format"]


def test_a_field_that_may_be_missing_may_be_null_instead():
    """The shape Apple's @Generable makes for optional fields."""
    item = {
        "type": "object", "additionalProperties": False, "required": ["name"],
        "properties": {"name": {"type": "string"}, "count": {"type": "integer"}},
    }  # fmt: skip
    schema = {
        "type": "object", "additionalProperties": False, "required": ["title"],
        "$defs": {"Item": item},
        "properties": {
            "title": {"type": "string", "description": "The title"},
            "items": {"type": "array", "items": {"$ref": "#/$defs/Item"}},
            "one": {"$ref": "#/$defs/Item", "description": "dropped"},
        },
    }  # fmt: skip
    made = form(schema)
    assert made["strict"] is True and made["name"] == "reply"
    null = {"type": "null"}
    assert made["schema"]["required"] == ["title", "items", "one"]
    assert made["schema"]["properties"] == {
        "title": {"type": "string", "description": "The title"},
        "items": {"anyOf": [{"type": "array", "items": {"$ref": "#/$defs/Item"}}, null]},
        "one": {"anyOf": [{"$ref": "#/$defs/Item"}, null]},
    }
    assert made["schema"]["$defs"]["Item"]["required"] == ["name", "count"]
    assert made["schema"]["$defs"]["Item"]["properties"]["count"] == {"anyOf": [{"type": "integer"}, null]}


def test_an_object_that_may_be_null_follows_the_strict_rules_too():
    inner = {"type": ["object", "null"], "properties": {"a": {"type": "string"}}}
    made = form({"type": "object", "properties": {"b": inner}, "required": ["b"]})
    assert made["strict"] is True
    assert made["schema"]["properties"]["b"] == {
        "type": ["object", "null"], "required": ["a"], "additionalProperties": False,
        "properties": {"a": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
    }  # fmt: skip


def _holding(field: object) -> dict:
    return {"type": "object", "properties": {"a": field}, "required": ["a"]}


@pytest.mark.parametrize("schema", [
    *map(_holding, [
        {"type": "array"}, {"type": ["array", "null"]}, {"type": "string", "format": "uri"},
        {"type": "string", "format": []}, {"type": "any"}, {"type": [["object"]]}, "text",
        {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
        {"enum": ["x"], "properties": {}}, {"anyOf": "x"},
    ]),
    {"type": "object", "$defs": []},
    {"type": "object", "$ref": "#/$defs/A", "$defs": {"A": {"type": "object"}}},
    {}, {"type": "array", "items": {"type": "string"}},
    {"type": "object", "properties": {"a": {"allOf": [{"type": "string"}]}}},
    {"type": "object", "properties": {"a": {}}},
    {"type": "object", "additionalProperties": {"type": "string"}},
])  # fmt: skip
def test_a_form_the_strict_rules_do_not_allow_is_sent_as_it_is(schema):
    made = form(schema)
    assert made["strict"] is False and made["schema"] == schema


# ----------------------------------------------------------------- the limits


@pytest.mark.parametrize(("change", "effort"), [
    ({"output_config": {"effort": "max"}}, "max"),
    ({"output_config": ..., "thinking": {"type": "disabled"}}, "low"),
    ({"output_config": ..., "thinking": {"type": "adaptive"}}, None),
])  # fmt: skip
def test_effort(change, effort):
    assert ready(**change).get("reasoning", {}).get("effort") == effort


def test_effort_max_is_one_step_lower_on_the_older_models():
    assert ready(MINI, output_config={"effort": "max"})["reasoning"] == {"effort": "xhigh"}


def test_options_these_models_refuse_are_left_out():
    sent = ready(temperature=0.5, top_p=0.9, top_k=5)
    assert not {"temperature", "top_p", "top_k", "cache_control"} & set(sent)


@pytest.mark.parametrize("change", [
    {"max_tokens": 15},
    # Counted as a picture but not sent, this once made the reserved amount negative.
    {"system": [{"type": "image", "source": {
        "type": "base64", "media_type": "image/png", "data": "A" * 400_000}}], "max_tokens": 16},
    {"system": [{"type": "thinking", "thinking": "x"}]},
    {"messages": [{"role": "system", "content": "x"}]},
    {"messages": [{"role": "user", "content": [{"type": "text", "text": 5}]}]},
    {"messages": [{"role": "user", "content": [{"type": "tool_use", "id": "a", "name": "b"}]}]},
    {"messages": [{"role": "assistant", "content": [{"type": "tool_result", "tool_use_id": "a"}]}]},
    {"messages": [{"role": "user", "content": [{"type": "tool_result", "content": "x"}]}]},
    {"messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": MARKER, "data": "QQ"}}]}]},
    {"tools": [{"input_schema": {}}]},
    {"tools": [{"name": "a", "input_schema": {}}], "tool_choice": {"type": MARKER}},
    {"tools": [{"name": "a", "input_schema": {}}], "tool_choice": MARKER},
    {"output_config": {"effort": MARKER}},
    {"output_config": {"effort": []}},
    {"output_config": MARKER},
    {"output_config": {"format": {"type": MARKER}}},
    {"output_config": {"format": {"type": "json_schema"}, "effort": 5}},
    {"thinking": MARKER, "output_config": ...},
])  # fmt: skip
async def test_a_request_that_cannot_be_translated_is_refused_before_it_costs(ask, change):
    w, reply, sent = await ask(**change)
    problem(reply, 400, "invalid_request_error")
    assert MARKER not in reply.text
    assert sent is None and w.spent() == 0


def test_the_most_a_call_can_cost_counts_the_picture_not_its_data():
    data = "A" * 400_000
    source = {"type": "base64", "media_type": "image/png", "data": data}
    picture = {"type": "image", "source": source}
    # One in the message itself, and one in what a tool gave back.
    content = [{"type": "tool_result", "tool_use_id": "a", "content": [picture]}, picture]
    raw = json.dumps(body(messages=[{"role": "user", "content": content}])).encode()
    sent, tokens = responses.ready(messages.check(raw, 16_000), LUNA)
    assert tokens == len(sent) - 2 * len(data) + 2 * messages.IMAGE_TOKENS + messages.EXTRA_TOKENS


def test_every_price_covers_its_own_worst_case():
    for model in prices.PRICES:
        for prompt in (1_000, 300_000):
            whole = prices.worst_case(model, prompt, 1_000)
            for usage in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
                spent = prices.Tokens.from_usage({usage: prompt, "output_tokens": 1_000})
                assert prices.cost(model, spent) <= whole


# ------------------------------------------------------------ what goes wrong


@pytest.mark.parametrize(("kind", "change", "reason"), [
    ("incomplete", {"incomplete_details": {"reason": "max_output_tokens"}}, "max_tokens"),
    ("incomplete", {"incomplete_details": {"reason": "content_filter"}}, "refusal"),
])  # fmt: skip
async def test_an_answer_that_ran_out(ask, kind, change, reason):
    w, reply, _ = await ask(reply=stream(sse(CREATED, text("a"), ended(kind, **change))))
    got = events(reply)
    assert [e["type"] for e in got[-3:]] == ["content_block_stop", "message_delta", "message_stop"]
    assert got[-2]["delta"]["stop_reason"] == reason
    assert w.spent() == COST


async def test_a_model_that_declines_says_so_in_text(ask):
    no = {"type": "response.refusal.delta", "output_index": 0, "content_index": 0, "delta": "No."}
    _, reply, _ = await ask(reply=stream(sse(CREATED, no, ended())))
    got = events(reply)
    assert got[2]["delta"] == {"type": "text_delta", "text": "No."}
    assert got[-2]["delta"]["stop_reason"] == "refusal"


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": 5}, {"input_tokens": "5", "output_tokens": 1}])
async def test_without_a_final_count_the_full_amount_stays(ask, usage):
    w, reply, _ = await ask(reply=stream(sse(CREATED, text("a"), ended(usage=usage))))
    got = events(reply)
    assert got[-2]["usage"] == {"output_tokens": 0}  # the app's package needs a number
    record = w.traces.written[0][1]
    assert record["outcome"] == "no_count"
    assert w.spent() == record["reserved_micros"] == record["cost_micros"]


@pytest.mark.parametrize(("last", "outcome"), [
    ([{"type": "error", "code": "server_error", "message": MARKER}], "api_error"),
    ([{"type": "error", "error": {"type": "too_many_requests", "message": MARKER}}], "rate_limit_error"),
    ([{"type": "error", "code": MARKER, "message": MARKER}], "http_error"),
    ([{"type": "response.failed", "response": {"error": {"code": "server_error", "message": MARKER}}}],
     "api_error"),
    ([ended("incomplete", incomplete_details={"reason": MARKER})], "ended_early"),
    ([], "ended_early"),
])  # fmt: skip
async def test_an_answer_that_breaks_off_is_never_taken_for_a_whole_one(ask, caplog, last, outcome):
    caplog.set_level(logging.DEBUG)
    w, reply, _ = await ask(reply=stream(sse(CREATED, text("a"), *last)))
    got = events(reply)
    assert got[-1]["type"] == "error"
    assert got[-1]["error"]["message"].startswith(gateway.MARK_CUT)
    record = w.traces.written[0][1]
    assert record["outcome"] == outcome
    assert w.spent() == record["reserved_micros"]
    kept = "\n".join(r.getMessage() for r in caplog.records) + json.dumps(w.traces.written)
    assert MARKER not in kept + reply.text


def _lab(status: int, headers: dict | None = None, **error) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": MARKER, **error}}, headers=headers or {})


@pytest.mark.parametrize(("lab", "status", "kind", "free"), [
    (_lab(400, type="invalid_request_error"), 400, "invalid_request_error", True),
    (_lab(400, code="content_filter", type=None), 400, "invalid_request_error", True),
    (_lab(401, code="invalid_api_key"), 502, "api_error", True),
    (_lab(403, code=MARKER), 502, "api_error", True),
    (_lab(404, code="DeploymentNotFound"), 502, "api_error", True),
    (_lab(429, {"retry-after": "7"}, code="rate_limit_exceeded"), 429, "rate_limit_error", True),
    (_lab(429, type="insufficient_quota", code="credit_balance_exhausted"), 502, "api_error", True),
    (_lab(429, type="insufficient_quota", code="project_spend_limit_exceeded"), 502, "api_error", True),
    (_lab(503, code="server_is_overloaded"), 529, "overloaded_error", True),
    (_lab(500, code="server_error"), 502, "api_error", False),
    (httpx.Response(502, text=MARKER), 502, "api_error", False),
    (httpx.Response(200, text=MARKER), 502, "api_error", False),
    (stream(sse({"type": "error", "code": "rate_limit_exceeded"})), 429, "rate_limit_error", False),
])  # fmt: skip
async def test_a_call_the_lab_refuses(ask, lab, status, kind, free):
    w, reply, _ = await ask(reply=lab)
    assert reply.status_code == status
    assert reply.json()["error"]["type"] == kind
    assert MARKER not in reply.text + json.dumps(w.traces.written)
    record = w.traces.written[0][1]
    assert w.spent() == (0 if free else record["reserved_micros"])
    if status == 429:
        assert reply.headers.get("retry-after") == lab.headers.get("retry-after")


@pytest.mark.parametrize(("model", "fetch"), [(LUNA, "openai_exchange"), (MINI, "identity")])
async def test_a_refused_token_is_not_used_again(make, model, fetch):  # noqa: F811
    w = make(settings={"GATEWAY_MODELS": json.dumps({"play-planner": model})})
    where = "openai_call" if model == LUNA else "foundry_call"
    _, token = await w.signed_in()
    w.fakes.reply(where, _lab(401, code="invalid_api_key"))
    await w.ask(token)
    before = len(w.fakes.requests_to(fetch))
    w.fakes.reply(where, stream(WHOLE))
    assert (await w.ask(token)).status_code == 200
    assert len(w.fakes.requests_to(fetch)) == before + 1


@pytest.mark.parametrize("lab_id", ["req_0a1b", "22222222-2222-2222-2222-222222222222", MARKER])
async def test_the_labs_request_id_is_kept_when_it_looks_like_one(ask, lab_id):
    reply = httpx.Response(200, content=WHOLE, headers={
        "content-type": "text/event-stream", "x-request-id": lab_id})  # fmt: skip
    w, _, _ = await ask(reply=reply)
    assert w.traces.written[0][1].get("lab_request_id") == (None if lab_id == MARKER else lab_id)


# ---------------------------------------------------------------- the settings


@pytest.mark.parametrize(("model", "gone"), [
    (LUNA, "OPENAI_SERVICE_ACCOUNT_ID"), (MINI, "FOUNDRY_ENDPOINT"),
])  # fmt: skip
def test_a_lab_that_is_not_set_up_is_found_at_the_start(make, monkeypatch, model, gone):  # noqa: F811
    monkeypatch.delenv(gone)
    make()  # Claude needs neither
    with pytest.raises(providers.ConfigError) as caught:
        make(settings={"GATEWAY_MODELS": json.dumps({"play-planner": model})})
    assert caught.value.missing == [gone]


@pytest.mark.parametrize("address", [
    "http://a.openai.azure.com", "https://a.openai.azure.com.evil.test", "https://evil.test",
    "https://a.b.openai.azure.com", "https://a.openai.azure.com:8443", "https://u:p" + "@a.openai.azure.com",
    "https://a.openai.azure.com?x=1", "nonsense", "https://[",
])  # fmt: skip
def test_the_azure_token_only_goes_to_foundry(address):
    with pytest.raises(providers.ConfigError) as caught:
        providers.FoundryConfig.from_env({"FOUNDRY_ENDPOINT": address})
    assert caught.value.invalid == ["FOUNDRY_ENDPOINT"]


def test_a_foundry_address():
    config = providers.FoundryConfig.from_env({"FOUNDRY_ENDPOINT": "https://aif-x-1.openai.azure.com/"})
    assert config.base_url == "https://aif-x-1.openai.azure.com/openai/v1"


def test_a_model_from_an_unknown_lab_is_refused(make):  # noqa: F811
    with pytest.raises(providers.ConfigError) as caught:
        make(settings={"GATEWAY_MODELS": '{"play-planner": "gemini/x"}'})
    assert caught.value.invalid == ["GATEWAY_MODELS"]
    assert Settings.from_env({}) is None
