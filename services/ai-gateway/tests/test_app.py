"""The HTTP surface: the health check, who may run a probe, and each probe
end to end against the fake endpoints."""

from __future__ import annotations

import json

import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import (
    ANTHROPIC_ACCESS,
    CLIENT_ID,
    IDENTITY_HEADER,
    OBJECT_ID,
    OPENAI_ACCESS,
    REPLY_TEXT,
    TENANT_ID,
    make_jwt,
)
from service import app as app_module

# Made up. 36 characters: the service treats anything under 32 as not set.
PROBE_TOKEN = "test-probe-token-0123456789-abcdefgh"
assert len(PROBE_TOKEN) >= app_module.MIN_PROBE_TOKEN_LENGTH
GOOD = {"Authorization": f"Bearer {PROBE_TOKEN}"}


@pytest.fixture
def client(world):
    app_module.app.state.transport = world.transport()
    try:
        yield TestClient(app_module.app)
    finally:
        app_module.app.state.transport = None


@pytest.fixture
def probes_on(monkeypatch):
    monkeypatch.setenv("PROBE_TOKEN", PROBE_TOKEN)


AUD_ID = "44444444-4444-4444-4444-444444444444"  # the `aud` conftest.make_jwt uses


def assert_nothing_private(response, world):
    """No token, no claim value and no reply text may reach the caller."""
    text = response.text
    for private in (
        world.identity_token,
        world.identity_token.split(".")[1],
        ANTHROPIC_ACCESS,
        OPENAI_ACCESS,
        OBJECT_ID,
        TENANT_ID,
        CLIENT_ID,
        REPLY_TEXT,
        PROBE_TOKEN,
    ):
        assert private not in text


# ------------------------------------------------------------ health check


def test_healthz_names_the_build_only_when_it_is_known(client, monkeypatch):
    monkeypatch.delenv("GATEWAY_BUILD", raising=False)
    assert "x-gateway-build" not in client.get("/healthz").headers
    monkeypatch.setenv("GATEWAY_BUILD", "abc123def456")
    assert client.get("/healthz").headers["x-gateway-build"] == "abc123def456"


def test_healthz_is_204_and_empty(client):
    response = client.get("/healthz")
    assert response.status_code == 204
    assert response.content == b""


# ------------------------------------------- nothing else when probes are off


@pytest.mark.parametrize("name", ["cold", "identity", "anthropic", "openai", "nope"])
def test_probes_do_not_exist_without_a_probe_token(client, world, name):
    for headers in ({}, GOOD, {"Authorization": "Bearer "}):
        response = client.post(f"/probe/{name}", headers=headers)
        assert response.status_code == 404
        assert response.json() == {"error": "not_found"}
    assert world.seen == []


def test_an_empty_probe_token_does_not_switch_probes_on(client, monkeypatch):
    monkeypatch.setenv("PROBE_TOKEN", "")
    assert client.post("/probe/cold", headers={"Authorization": "Bearer "}).status_code == 404


@pytest.mark.parametrize(
    "token",
    [
        "x",
        "short-token",
        "a" * 31,  # one under the minimum
        " " * 40,  # long, but nothing once the spaces are stripped
        "a" * 31 + "\n",  # the newline does not count towards the length
        "  " + "a" * 31 + "  ",
    ],
)
def test_a_short_probe_token_does_not_switch_probes_on(client, world, monkeypatch, token):
    # A short token could be guessed, and each success spends provider money.
    # The owner's own (short) token gets the same 404 as everybody else.
    monkeypatch.setenv("PROBE_TOKEN", token)
    for name in ("cold", "anthropic", "nope"):
        for headers in ({}, {"Authorization": f"Bearer {token}"}, {"Authorization": f"Bearer {token.strip()}"}):
            response = client.post(f"/probe/{name}", headers=headers)
            assert response.status_code == 404
            assert response.json() == {"error": "not_found"}
    assert world.seen == []


def test_a_probe_token_of_exactly_the_minimum_length_works(client, monkeypatch):
    token = "b" * app_module.MIN_PROBE_TOKEN_LENGTH
    assert app_module.MIN_PROBE_TOKEN_LENGTH == 32
    monkeypatch.setenv("PROBE_TOKEN", token)
    assert client.post("/probe/cold", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.post("/probe/cold", headers={"Authorization": f"Bearer {token[:-1]}"}).status_code == 401


def test_a_probe_token_stored_with_a_trailing_newline_still_works(client, monkeypatch):
    monkeypatch.setenv("PROBE_TOKEN", PROBE_TOKEN + "\n")
    assert client.post("/probe/cold", headers=GOOD).status_code == 200
    assert client.post("/probe/cold", headers={"Authorization": "Bearer wrong"}).status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/"),
        ("GET", "/docs"),
        ("GET", "/redoc"),
        ("GET", "/openapi.json"),
        ("GET", "/probe/cold"),
        ("POST", "/healthz"),
        ("POST", "/probe"),
        ("POST", "/probe/cold/extra"),
        # A trailing slash must not answer with a redirect to the real path:
        # that would tell a stranger the path exists.
        ("POST", "/probe/cold/"),
        ("POST", "/probe/"),
        ("GET", "/healthz/"),
        ("HEAD", "/probe/cold"),
        ("PUT", "/probe/cold"),
        ("DELETE", "/healthz"),
    ],
)
@pytest.mark.parametrize("probes", ["on", "off"])
def test_no_other_path_answers(client, monkeypatch, method, path, probes):
    if probes == "on":
        monkeypatch.setenv("PROBE_TOKEN", PROBE_TOKEN)
    # follow_redirects=False: a redirect has to be seen here, not followed.
    response = client.request(method, path, headers=GOOD, follow_redirects=False)
    assert response.status_code == 404
    assert "location" not in response.headers
    if method != "HEAD":
        assert response.json() == {"error": "not_found"}


# ------------------------------------------------------------ probe sign-in


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Bearer {PROBE_TOKEN}x"},
        {"Authorization": f"Bearer {PROBE_TOKEN[:-1]}"},
        {"Authorization": f"Basic {PROBE_TOKEN}"},
        {"Authorization": PROBE_TOKEN},
        # not ASCII: must be refused, not crash the comparison
        {"Authorization": f"Bearer {PROBE_TOKEN.replace('e', '\u00e9', 1)}".encode("utf-8")},
        # two tokens, or the right one with something after it
        {"Authorization": f"Bearer wrong {PROBE_TOKEN}"},
        {"Authorization": f"Bearer {PROBE_TOKEN} extra"},
        {"X-Probe-Token": PROBE_TOKEN},
    ],
)
def test_probe_refuses_a_missing_or_wrong_token(client, world, probes_on, headers):
    response = client.post("/probe/anthropic", headers=headers)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}
    assert response.headers["www-authenticate"] == "Bearer"
    assert world.seen == []  # refused before any outside call


def test_probe_token_in_the_query_string_is_not_accepted(client, probes_on):
    assert client.post(f"/probe/cold?token={PROBE_TOKEN}").status_code == 401


def test_wrong_token_is_refused_before_the_probe_name_is_looked_at(client, probes_on):
    assert client.post("/probe/nope", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/probe/nope", headers=GOOD).status_code == 404


def test_bearer_scheme_is_not_case_sensitive(client, probes_on):
    assert client.post("/probe/cold", headers={"Authorization": f"bearer {PROBE_TOKEN}"}).status_code == 200


# -------------------------------------------------------------------- cold


def test_cold_reports_uptime(client, probes_on):
    response = client.post("/probe/cold", headers=GOOD)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["ok"] is True
    assert body["probe"] == "cold"
    assert body["detail"]["uptime_seconds"] >= 0
    assert body["timings_ms"]["total_ms"] >= 0


# ---------------------------------------------------------------- identity


def test_identity_describes_the_token_and_nothing_more(client, world, probes_on, full_env):
    response = client.post("/probe/identity", headers=GOOD)

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["detail"] == {
        "audience": "anthropic",
        "token": {
            "claim_names": ["aud", "azp", "exp", "iat", "iss", "oid", "sub", "tid", "ver"],
            "header_names": ["alg", "kid", "typ"],
            "iss_host": "login.microsoftonline.com",
            "ver": "2.0",
            "lifetime_seconds": 86400,
            "has_jti": False,
            # the shape of `aud`, and how it compares with what was asked for
            "aud_form": "guid",
            "aud_is": "something_else",
            "client_id_claim": "azp",
        },
    }
    assert set(body["timings_ms"]) == {"identity_ms", "total_ms"}
    assert world.seen[0].url.params["resource"] == "api://anthropic-audience"
    assert_nothing_private(response, world)
    assert AUD_ID not in response.text


def test_identity_compares_aud_with_the_audience_that_was_asked_for(client, world, probes_on, full_env, monkeypatch):
    # What Anthropic's guide says a version 2 token carries: the bare client ID.
    monkeypatch.setenv("ANTHROPIC_WIF_AUDIENCE", f"api://{AUD_ID}")
    token = client.post("/probe/identity", headers=GOOD).json()["detail"]["token"]
    assert (token["aud_form"], token["aud_is"]) == ("guid", "requested_audience_without_api_prefix")

    # A version 1 token: the URI itself, and `appid` instead of `azp`.
    world.identity_token = make_jwt({"aud": f"api://{AUD_ID}", "appid": CLIENT_ID, "ver": "1.0"})
    response = client.post("/probe/identity", headers=GOOD)
    token = response.json()["detail"]["token"]
    assert (token["aud_form"], token["aud_is"]) == ("api_uri", "requested_audience")
    assert token["client_id_claim"] == "appid"
    assert AUD_ID not in response.text
    assert CLIENT_ID not in response.text


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": float("inf"), "iat": 1, "iss": "https://login.microsoftonline.com/x"},
        {"exp": 10, "iat": float("nan")},
        {"iss": "https://[bad", "exp": 10, "iat": 1},
        {"aud": {"odd": 1}, "iss": 5, "ver": 2},
    ],
)
def test_identity_does_not_crash_on_an_odd_token(client, world, probes_on, full_env, claims):
    world.identity_token = make_jwt(claims)
    response = client.post("/probe/identity", headers=GOOD)
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_identity_with_a_malformed_endpoint_setting(client, world, probes_on, full_env, monkeypatch):
    monkeypatch.setenv("IDENTITY_ENDPOINT", "http://identity.test:port/msi/token")
    response = client.post("/probe/identity", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"] == {
        "stage": "identity",
        "error": "identity_endpoint_unreachable",
        "status": None,
    }
    assert world.seen == []


def test_identity_can_ask_for_the_openai_audience(client, world, probes_on, full_env):
    response = client.post("/probe/identity?audience=openai", headers=GOOD)
    assert response.json()["detail"]["audience"] == "openai"
    assert world.seen[0].url.params["resource"] == "api://openai-audience"


def test_identity_will_not_fetch_for_an_audience_the_caller_names(client, world, probes_on, full_env):
    response = client.post("/probe/identity?audience=https://management.azure.com/", headers=GOOD)
    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert world.seen == []


def test_identity_says_which_setting_is_missing(client, probes_on):
    response = client.post("/probe/identity", headers=GOOD)
    assert response.status_code == 503
    assert response.json()["detail"] == {
        "stage": "config",
        "error": "not_configured",
        "missing": ["ANTHROPIC_WIF_AUDIENCE"],
    }


def test_identity_outside_azure(client, probes_on, full_env, monkeypatch):
    monkeypatch.delenv("IDENTITY_ENDPOINT")
    response = client.post("/probe/identity", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"] == {
        "stage": "identity",
        "error": "identity_endpoint_not_set",
        "status": None,
    }


def test_identity_endpoint_refuses(client, world, probes_on, full_env):
    world.reply("identity", httpx.Response(400, json={"error_description": "AADSTS50001 detail"}))
    response = client.post("/probe/identity", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"]["error"] == "identity_endpoint_refused"
    assert response.json()["detail"]["status"] == 400
    assert "AADSTS" not in response.text


def test_identity_token_that_is_not_a_jwt(client, world, probes_on, full_env):
    world.identity_token = "opaque-token"
    response = client.post("/probe/identity", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"]["error"] == "token_not_a_jwt"
    assert "opaque-token" not in response.text


# --------------------------------------------------------------- anthropic


def test_anthropic_end_to_end(client, world, probes_on, full_env):
    response = client.post("/probe/anthropic", headers=GOOD)

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["detail"] == {
        "token_expires_in": 600,
        "token_scope": "workspace:inference",
        "model": "claude-test-model",
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 14, "output_tokens": 4},
        "request_id": "req_a1",
    }
    assert set(body["timings_ms"]) == {
        "identity_ms",
        "exchange_ms",
        "call_ttfb_ms",
        "call_first_event_ms",
        "call_first_text_ms",
        "call_ms",
        "total_ms",
    }
    assert all(isinstance(v, int) for v in body["timings_ms"].values())

    # the identity token fetched for Anthropic's audience is what was exchanged
    assert [world._key(r) for r in world.seen] == ["identity", "anthropic_exchange", "anthropic_call"]
    assert world.seen[0].url.params["resource"] == "api://anthropic-audience"
    assert world.identity_token.encode() in world.seen[1].content
    assert world.seen[2].headers["authorization"] == f"Bearer {ANTHROPIC_ACCESS}"
    assert_nothing_private(response, world)


def test_anthropic_rich_mode(client, world, probes_on, full_env):
    response = client.post("/probe/anthropic?mode=rich", headers=GOOD)

    assert response.status_code == 200
    detail = response.json()["detail"]
    # the fake provider's reply is not JSON, so it does not pass
    assert detail["image_sent"] is True
    assert detail["structured_valid"] is False
    assert detail["answer_correct"] is False
    sent = json.loads(world.requests_to("anthropic_call")[0].content)
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert_nothing_private(response, world)


def test_anthropic_mode_must_be_known(client, world, probes_on, full_env):
    response = client.post("/probe/anthropic?mode=other", headers=GOOD)

    assert response.status_code == 400
    assert response.json()["detail"] == {"stage": "request", "error": "mode must be plain or rich"}
    assert world.seen == []


def test_anthropic_not_configured(client, world, probes_on):
    response = client.post("/probe/anthropic", headers=GOOD)
    assert response.status_code == 503
    assert response.json()["detail"]["missing"] == [
        "ANTHROPIC_WIF_AUDIENCE",
        "ANTHROPIC_FEDERATION_RULE_ID",
        "ANTHROPIC_ORGANIZATION_ID",
        "ANTHROPIC_MODEL",
    ]
    assert world.seen == []


@pytest.mark.parametrize(
    ("setting", "address"),
    [
        ("ANTHROPIC_BASE_URL", "http://anthropic.test"),
        ("ANTHROPIC_BASE_URL", "https://elsewhere.test"),
        ("ANTHROPIC_BASE_URL", "https://user:pw@anthropic.test"),
        ("ANTHROPIC_BASE_URL", "https://[bad"),
    ],
)
def test_anthropic_address_that_is_not_allowed(client, world, probes_on, full_env, monkeypatch, setting, address):
    monkeypatch.setenv(setting, address)
    response = client.post("/probe/anthropic", headers=GOOD)
    assert response.status_code == 503
    assert response.json()["detail"] == {
        "stage": "config",
        "error": "not_configured",
        "missing": [],
        "invalid": [setting],
    }
    assert address not in response.text
    assert world.seen == []  # not even the identity token was fetched


def test_anthropic_exchange_refused_stops_before_the_model_call(client, world, probes_on, full_env):
    world.reply(
        "anthropic_exchange",
        httpx.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "Authentication failed"}}),
    )
    response = client.post("/probe/anthropic", headers=GOOD)

    assert response.status_code == 502
    body = response.json()
    assert body["ok"] is False
    assert body["detail"]["stage"] == "exchange"
    assert body["detail"]["status"] == 401
    assert body["detail"]["error"] == "authentication_error"
    assert set(body["timings_ms"]) == {"identity_ms", "exchange_ms", "total_ms"}
    assert world.requests_to("anthropic_call") == []
    assert_nothing_private(response, world)


def test_anthropic_call_refused(client, world, probes_on, full_env):
    world.reply(
        "anthropic_call",
        httpx.Response(403, json={"type": "error", "error": {"type": "permission_error", "message": "no"}}),
    )
    response = client.post("/probe/anthropic", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"]["stage"] == "call"
    assert response.json()["detail"]["error"] == "permission_error"
    assert_nothing_private(response, world)


# ------------------------------------------------------------------ openai


def test_openai_end_to_end(client, world, probes_on, full_env):
    response = client.post("/probe/openai", headers=GOOD)

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["detail"] == {
        "token_expires_in": 3600,
        "token_scope": "api.model.request",
        "model": "gpt-test-model",
        "status": "completed",
        "usage": {
            "input_tokens": 12,
            "output_tokens": 3,
            "total_tokens": 15,
            "cached_tokens": 0,
            "reasoning_tokens": 0,
        },
        "request_id": "req_o1",
    }
    assert [world._key(r) for r in world.seen] == ["identity", "openai_exchange", "openai_call"]
    assert world.seen[0].url.params["resource"] == "api://openai-audience"
    assert world.identity_token.encode() in world.seen[1].content
    assert world.seen[2].headers["authorization"] == f"Bearer {OPENAI_ACCESS}"
    assert_nothing_private(response, world)


def test_openai_not_configured(client, world, probes_on):
    response = client.post("/probe/openai", headers=GOOD)
    assert response.status_code == 503
    assert "OPENAI_IDENTITY_PROVIDER_ID" in response.json()["detail"]["missing"]
    assert world.seen == []


def test_openai_addresses_that_are_not_allowed(client, world, probes_on, full_env, monkeypatch):
    monkeypatch.setenv("OPENAI_TOKEN_URL", "https://elsewhere.test/oauth/token")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://openai.test/v1")
    response = client.post("/probe/openai", headers=GOOD)
    assert response.status_code == 503
    assert response.json()["detail"]["missing"] == []
    assert response.json()["detail"]["invalid"] == ["OPENAI_TOKEN_URL", "OPENAI_BASE_URL"]
    assert "elsewhere" not in response.text
    assert world.seen == []


def test_openai_exchange_refused_stops_before_the_model_call(client, world, probes_on, full_env):
    world.reply("openai_exchange", httpx.Response(400, json={"error": "invalid_grant", "error_description": "no mapping matched"}))
    response = client.post("/probe/openai", headers=GOOD)

    assert response.status_code == 502
    assert response.json()["detail"] == {
        "stage": "exchange",
        "status": 400,
        "error": "invalid_grant",
        "message": "no mapping matched",
        "request_id": None,
    }
    assert world.requests_to("openai_call") == []
    assert_nothing_private(response, world)


def test_openai_call_refused_by_spend_limit(client, world, probes_on, full_env):
    world.reply(
        "openai_call",
        httpx.Response(429, json={"error": {"message": "limit", "code": "project_spend_limit_exceeded"}}),
    )
    response = client.post("/probe/openai", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"]["status"] == 429
    assert response.json()["detail"]["error"] == "project_spend_limit_exceeded"


def test_a_probe_keeps_working_when_the_provider_cannot_be_reached(client, world, probes_on, full_env):
    world.reply("openai_exchange", httpx.ConnectError("down"))
    response = client.post("/probe/openai", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"]["error"] == "unreachable"


# ------------------------------------------------- tokens stay where they belong


def test_the_http_client_ignores_the_environment_and_follows_no_redirect():
    client = app_module._http_client()
    assert client.trust_env is False
    assert client.follow_redirects is False


@pytest.mark.parametrize(
    ("probe", "step", "stage", "sent"),
    [
        ("identity", "identity", "identity", ["identity"]),
        ("anthropic", "anthropic_exchange", "exchange", ["identity", "anthropic_exchange"]),
        ("anthropic", "anthropic_call", "call", ["identity", "anthropic_exchange", "anthropic_call"]),
        ("openai", "openai_exchange", "exchange", ["identity", "openai_exchange"]),
        ("openai", "openai_call", "call", ["identity", "openai_exchange", "openai_call"]),
    ],
)
def test_a_redirect_is_never_followed(client, world, probes_on, full_env, probe, step, stage, sent):
    # Following it would carry a token to wherever the reply points.
    world.reply(step, httpx.Response(307, headers={"location": "https://elsewhere.test/collect"}))
    response = client.post(f"/probe/{probe}", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"]["stage"] == stage
    assert response.json()["detail"]["status"] == 307
    assert [world._key(r) for r in world.seen] == sent
    assert all(r.url.host != "elsewhere.test" for r in world.seen)


def test_an_echoed_token_does_not_reach_the_caller(client, world, probes_on, full_env):
    token = world.identity_token
    world.reply(
        "anthropic_exchange",
        httpx.Response(
            400,
            json={"error": {"type": token[:79], "message": f"bad assertion {token[:150]} / {token[60:140]}"}},
            headers={"request-id": token[:60]},
        ),
    )
    response = client.post("/probe/anthropic", headers=GOOD)
    assert response.status_code == 502
    assert response.json()["detail"]["stage"] == "exchange"
    assert not any(token[i : i + 16] in response.text for i in range(len(token) - 15))
    assert_nothing_private(response, world)

    world.replies.clear()
    world.reply(
        "openai_call",
        httpx.Response(401, json={"error": {"code": OPENAI_ACCESS, "message": f"Incorrect token: {OPENAI_ACCESS[:-3]}"}}),
    )
    response = client.post("/probe/openai", headers=GOOD)
    assert response.status_code == 502
    assert OPENAI_ACCESS[:20] not in response.text
    assert_nothing_private(response, world)


def test_an_unexpected_error_still_answers_in_the_usual_shape(client, world, probes_on, full_env, monkeypatch):
    async def broken(request, timer):
        raise RuntimeError(f"text that must not be shown: {REPLY_TEXT}")

    monkeypatch.setitem(app_module.PROBES, "cold", broken)
    response = client.post("/probe/cold", headers=GOOD)
    assert response.status_code == 502
    body = response.json()
    assert body["ok"] is False
    assert body["detail"] == {"stage": "internal", "error": "RuntimeError"}
    assert body["timings_ms"]["total_ms"] >= 0
    assert "must not be shown" not in response.text
    assert_nothing_private(response, world)


# -------------------------------------------------------------------- logs


def test_httpx_request_lines_are_kept_out_of_the_log():
    # httpx logs each request's full address at INFO, query string included.
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def _break_nothing(world):
    pass


def _exchange_refused(world):
    world.reply(
        "anthropic_exchange",
        httpx.Response(401, json={"error": {"type": "authentication_error", "message": world.identity_token}}),
    )
    world.reply(
        "openai_exchange",
        httpx.Response(400, json={"error": "invalid_grant", "error_description": world.identity_token}),
    )


def _call_refused(world):
    world.reply("anthropic_call", httpx.Response(403, json={"error": {"type": "permission_error", "message": ANTHROPIC_ACCESS}}))
    world.reply("openai_call", httpx.Response(429, json={"error": {"code": "rate_limit", "message": OPENAI_ACCESS}}))


def _stream_cut(world):
    cut = b"data: " + b'{"type": "content_block_delta", "delta": {"type": "text_delta", "text": "' + REPLY_TEXT.encode() + b'"}}' + b"\n\n"
    world.reply("anthropic_call", httpx.Response(200, content=cut))
    world.reply("openai_call", httpx.Response(200, content=b'data: {"type": "response.output_text.delta", "delta": "' + REPLY_TEXT.encode() + b'"}\n\n'))


def _identity_refused(world):
    world.reply("identity", httpx.Response(400, json={"error_description": "AADSTS50001 detail"}))


@pytest.mark.parametrize("breakage", [_break_nothing, _exchange_refused, _call_refused, _stream_cut, _identity_refused])
def test_nothing_private_is_logged(client, world, probes_on, full_env, caplog, breakage):
    """Logs are a second place text can leak. Run every probe with every
    logger at DEBUG and look for tokens, claim values and reply text."""
    breakage(world)
    with caplog.at_level(logging.DEBUG):
        for path in ("/probe/cold", "/probe/identity", "/probe/identity?audience=openai", "/probe/anthropic", "/probe/openai", "/probe/nope"):
            client.post(path, headers=GOOD)
        client.post("/probe/anthropic", headers={"Authorization": "Bearer wrong-" + PROBE_TOKEN})

    assert world.seen  # the probes did run
    logged = "\n".join(
        f"{record.getMessage()} {record.exc_text or ''} {record.exc_info or ''}" for record in caplog.records
    ) + caplog.text
    for private in (
        world.identity_token,
        world.identity_token.split(".")[1],
        ANTHROPIC_ACCESS,
        OPENAI_ACCESS,
        IDENTITY_HEADER,
        OBJECT_ID,
        TENANT_ID,
        CLIENT_ID,
        AUD_ID,
        REPLY_TEXT,
        PROBE_TOKEN,
        "api://anthropic-audience",
        "AADSTS",
    ):
        assert private not in logged


@pytest.mark.parametrize("pad", ["-1", "x", "1.5", "40001"])
def test_openai_pad_must_be_a_small_whole_number(client, world, probes_on, full_env, pad):
    response = client.post(f"/probe/openai?pad={pad}", headers=GOOD)

    assert response.status_code == 400
    assert response.json()["detail"]["stage"] == "request"
    assert world.seen == []


def test_openai_padded_end_to_end(client, world, probes_on, full_env):
    response = client.post("/probe/openai?pad=6", headers=GOOD)

    assert response.status_code == 200
    sent = json.loads(world.requests_to("openai_call")[0].content)["input"]
    assert len(sent.split("\n\n")[0].split()) == 6
    assert_nothing_private(response, world)


# -------------------------------------------------------------- databricks


def test_databricks_end_to_end(client, world, probes_on, full_env):
    response = client.post("/probe/databricks", headers=GOOD)

    assert response.status_code == 200
    body = response.json()
    assert body["detail"] == {
        "experiment_found": True,
        "lifecycle_stage": "active",
        "tag_written": True,
    }
    assert set(body["timings_ms"]) == {"identity_ms", "read_ms", "write_ms", "total_ms"}
    identity_call, read, write = world.seen
    # the token is asked for Azure Databricks itself, and sent as it is
    assert identity_call.url.params["resource"] == "2ff814a6-3304-4ab8-85cb-cd0e6f879c1d"
    assert read.headers["authorization"] == f"Bearer {world.identity_token}"
    assert read.url.params["experiment_id"] == "4242"
    sent = json.loads(write.content)
    assert sent["experiment_id"] == "4242" and sent["key"] == "gateway.probe_last_write"
    assert_nothing_private(response, world)


def test_databricks_refused(client, world, probes_on, full_env):
    world.reply(
        "databricks_read",
        httpx.Response(403, json={"error_code": "PERMISSION_DENIED", "message": "no"}),
    )
    response = client.post("/probe/databricks", headers=GOOD)

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert (detail["stage"], detail["status"], detail["error"]) == ("read", 403, "PERMISSION_DENIED")
    assert world.requests_to("databricks_write") == []
    assert_nothing_private(response, world)


@pytest.mark.parametrize(
    "setting, value",
    [
        ("DATABRICKS_HOST", "http://databricks.test"),
        ("DATABRICKS_HOST", "https://evil.example"),
        ("DATABRICKS_HOST", "https://adb-1.2.azuredatabricks.net.evil.example"),
        ("DATABRICKS_HOST", "https://user:pw@databricks.test"),
        ("DATABRICKS_HOST", "https://databricks.test/elsewhere"),
        ("DATABRICKS_EXPERIMENT_ID", "12 or 1"),
    ],
)
def test_databricks_settings_that_are_not_allowed(client, world, probes_on, full_env, monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    response = client.post("/probe/databricks", headers=GOOD)

    assert response.status_code == 503
    assert response.json()["detail"]["invalid"] == [setting]
    assert world.seen == []


def test_a_real_workspace_address_is_accepted():
    from service import providers

    config = providers.DatabricksConfig.from_env(
        {"DATABRICKS_HOST": "https://adb-1234567890.12.azuredatabricks.net/", "DATABRICKS_EXPERIMENT_ID": "7"}
    )
    assert config.host == "https://adb-1234567890.12.azuredatabricks.net"


# ------------------------------------------------------------------- trace


def test_trace_probe_end_to_end(client, world, probes_on, full_env, monkeypatch):
    import sys
    import types

    calls = {}

    class Span:
        trace_id = "trace:/cat.sch.1/abc"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def set_attributes(self, values):
            calls["attributes"] = values

    fake = types.SimpleNamespace(
        __version__="0.test",
        set_tracking_uri=lambda uri: calls.__setitem__("uri", uri),
        set_experiment=lambda experiment_id: calls.__setitem__("experiment", experiment_id),
        start_span=lambda name, span_type: Span(),
        flush_trace_async_logging=lambda: calls.__setitem__("flushed", True),
    )
    monkeypatch.setitem(sys.modules, "mlflow", fake)
    monkeypatch.setenv("DATABRICKS_TRACE_EXPERIMENT_ID", "99")
    monkeypatch.setenv("DATABRICKS_TOKEN", "")

    response = client.post("/probe/trace", headers=GOOD)

    assert response.status_code == 200
    body = response.json()
    assert body["detail"] == {"trace_id": "trace:/cat.sch.1/abc", "mlflow_version": "0.test"}
    assert {"identity_ms", "import_ms", "setup_ms", "write_ms"} <= set(body["timings_ms"])
    assert calls["uri"] == "databricks" and calls["experiment"] == "99" and calls["flushed"]
    # numbers and fixed words only
    assert set(calls["attributes"]) == {
        "gw.provider", "gw.model", "gw.input_tokens", "gw.output_tokens", "gw.origin",
    }
    assert world.seen[0].url.params["resource"] == "2ff814a6-3304-4ab8-85cb-cd0e6f879c1d"
    assert_nothing_private(response, world)


def test_trace_probe_needs_its_experiment(client, world, probes_on, full_env):
    response = client.post("/probe/trace", headers=GOOD)

    assert response.status_code == 503
    assert response.json()["detail"]["missing"] == ["DATABRICKS_TRACE_EXPERIMENT_ID"]
    assert world.seen == []
