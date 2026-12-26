"""Both token exchanges and both tiny model calls, against fake providers."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from conftest import ANTHROPIC_ACCESS, FULL_ENV, OPENAI_ACCESS, REPLY_TEXT, sse
from service import providers


def run(world, work):
    async def go():
        async with world.client() as client:
            return await work(client)

    return asyncio.run(go())


def anthropic_config(**changes):
    return providers.AnthropicConfig.from_env({**FULL_ENV, **changes})


def openai_config(**changes):
    return providers.OpenAIConfig.from_env({**FULL_ENV, **changes})


def body_of(request: httpx.Request) -> dict:
    return json.loads(request.content)


# ------------------------------------------------------------------ config


def test_anthropic_config_lists_every_missing_setting():
    with pytest.raises(providers.ConfigError) as caught:
        providers.AnthropicConfig.from_env({"ANTHROPIC_MODEL": "m"})
    assert caught.value.missing == [
        "ANTHROPIC_WIF_AUDIENCE",
        "ANTHROPIC_FEDERATION_RULE_ID",
        "ANTHROPIC_ORGANIZATION_ID",
    ]


def test_openai_config_lists_every_missing_setting():
    with pytest.raises(providers.ConfigError) as caught:
        providers.OpenAIConfig.from_env({})
    assert caught.value.missing == [
        "OPENAI_WIF_AUDIENCE",
        "OPENAI_IDENTITY_PROVIDER_ID",
        "OPENAI_SERVICE_ACCOUNT_ID",
        "OPENAI_MODEL",
    ]


def test_config_defaults_point_at_the_real_providers():
    env = {k: v for k, v in FULL_ENV.items() if not k.endswith("_URL")}
    assert providers.AnthropicConfig.from_env(env).base_url == "https://api.anthropic.com"
    assert providers.AnthropicConfig.from_env(env).version == "2026-10-21"
    assert providers.OpenAIConfig.from_env(env).token_url == "https://auth.openai.com/oauth/token"
    assert providers.OpenAIConfig.from_env(env).base_url == "https://api.openai.com/v1"


@pytest.mark.parametrize(("given", "used"), [("", 16), ("abc", 16), ("4", 16), ("64", 64), ("9999", 256)])
def test_output_token_limit_stays_small(given, used):
    assert anthropic_config(PROBE_MAX_OUTPUT_TOKENS=given).max_tokens == used


# ------------------------------------------------- where a token may be sent


def test_only_the_real_provider_hosts_are_built_in():
    # conftest adds the fakes' .test names for the tests. Nothing else is listed.
    assert providers.ANTHROPIC_HOSTS - {"anthropic.test"} == {"api.anthropic.com"}
    assert providers.OPENAI_TOKEN_HOSTS - {"auth.openai.test"} == {"auth.openai.com"}
    assert providers.OPENAI_API_HOSTS - {"openai.test"} == {"api.openai.com"}


def test_the_fake_hosts_are_refused_without_the_test_only_addition(monkeypatch):
    monkeypatch.setattr(providers, "ANTHROPIC_HOSTS", frozenset({"api.anthropic.com"}))
    monkeypatch.setattr(providers, "OPENAI_TOKEN_HOSTS", frozenset({"auth.openai.com"}))
    monkeypatch.setattr(providers, "OPENAI_API_HOSTS", frozenset({"api.openai.com"}))
    with pytest.raises(providers.ConfigError) as caught:
        providers.AnthropicConfig.from_env(FULL_ENV)
    assert (caught.value.missing, caught.value.invalid) == ([], ["ANTHROPIC_BASE_URL"])
    with pytest.raises(providers.ConfigError) as caught:
        providers.OpenAIConfig.from_env(FULL_ENV)
    assert (caught.value.missing, caught.value.invalid) == ([], ["OPENAI_TOKEN_URL", "OPENAI_BASE_URL"])


BAD_ADDRESSES = [
    "http://api.anthropic.com",  # not https
    "https://evil.test",  # another host
    "https://api.anthropic.com.evil.test",  # a host that only starts the same
    "https://evil.test/api.anthropic.com",
    # a user name and password (written in two pieces so tools/scrub.py does
    # not read it as an e-mail address)
    "https://user:pw" + "@api.anthropic.com",
    "https://api.anthropic.com@evil.test",
    "https://api.anthropic.com:8443",  # another port
    "https://api.anthropic.com/?next=evil",  # a query
    "https://api.anthropic.com/#evil",  # a fragment
    "https://[bad",  # not an address at all
    "https://api.anthropic.com:port",
    "api.anthropic.com",  # no scheme
    "//api.anthropic.com",
]


@pytest.mark.parametrize("address", BAD_ADDRESSES)
def test_anthropic_address_cannot_point_anywhere_else(address):
    with pytest.raises(providers.ConfigError) as caught:
        anthropic_config(ANTHROPIC_BASE_URL=address)
    assert caught.value.invalid == ["ANTHROPIC_BASE_URL"]
    # the error names the setting and never repeats its value
    assert address not in str(caught.value)


@pytest.mark.parametrize("address", BAD_ADDRESSES)
def test_openai_addresses_cannot_point_anywhere_else(address):
    address = address.replace("api.anthropic.com", "auth.openai.com")
    with pytest.raises(providers.ConfigError) as caught:
        openai_config(OPENAI_TOKEN_URL=address)
    assert caught.value.invalid == ["OPENAI_TOKEN_URL"]
    address = address.replace("auth.openai.com", "api.openai.com")
    with pytest.raises(providers.ConfigError) as caught:
        openai_config(OPENAI_BASE_URL=address)
    assert caught.value.invalid == ["OPENAI_BASE_URL"]


def test_the_two_openai_hosts_are_not_interchangeable():
    # The identity token goes to the token host only, the access token to the API host only.
    with pytest.raises(providers.ConfigError) as caught:
        openai_config(
            OPENAI_TOKEN_URL="https://api.openai.com/oauth/token",
            OPENAI_BASE_URL="https://auth.openai.com/v1",
        )
    assert caught.value.invalid == ["OPENAI_TOKEN_URL", "OPENAI_BASE_URL"]


def test_an_address_may_change_the_path_only():
    assert anthropic_config(ANTHROPIC_BASE_URL="https://api.anthropic.com:443/eu/").base_url == (
        "https://api.anthropic.com:443/eu"
    )
    assert openai_config(OPENAI_BASE_URL="https://api.openai.com/v2").base_url == "https://api.openai.com/v2"


def test_a_missing_setting_is_reported_before_a_bad_address():
    with pytest.raises(providers.ConfigError) as caught:
        providers.AnthropicConfig.from_env({"ANTHROPIC_BASE_URL": "http://evil.test"})
    assert "ANTHROPIC_MODEL" in caught.value.missing
    assert caught.value.invalid == []


# --------------------------------------------------------- Anthropic exchange


def test_anthropic_exchange_sends_the_documented_body(world):
    result = run(world, lambda c: providers.exchange_anthropic(c, anthropic_config(), "IDENTITY.JWT.X"))

    assert result.access_token == ANTHROPIC_ACCESS
    assert result.expires_in == 600
    assert result.scope == "workspace:inference"
    (request,) = world.requests_to("anthropic_exchange")
    assert request.method == "POST"
    assert request.headers["content-type"] == "application/json"
    assert "authorization" not in request.headers
    assert body_of(request) == {
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": "IDENTITY.JWT.X",
        "federation_rule_id": "fdrl_test",
        "organization_id": "00000000-0000-0000-0000-000000000000",
        "service_account_id": "svac_test",
        "workspace_id": "wrkspc_test",
    }


def test_anthropic_exchange_leaves_out_unset_optional_ids(world):
    config = anthropic_config(ANTHROPIC_SERVICE_ACCOUNT_ID="", ANTHROPIC_WORKSPACE_ID="")
    run(world, lambda c: providers.exchange_anthropic(c, config, "J"))
    sent = body_of(world.requests_to("anthropic_exchange")[0])
    assert "service_account_id" not in sent
    assert "workspace_id" not in sent


def test_anthropic_exchange_refused(world):
    world.reply(
        "anthropic_exchange",
        httpx.Response(
            401,
            json={"type": "error", "error": {"type": "authentication_error", "message": "Authentication failed"}},
            headers={"request-id": "req_x"},
        ),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.exchange_anthropic(c, anthropic_config(), "J"))
    assert caught.value.as_detail() == {
        "stage": "exchange",
        "status": 401,
        "error": "authentication_error",
        "message": "Authentication failed",
        "request_id": "req_x",
    }


def test_exchange_error_text_never_repeats_the_token_we_sent(world):
    secret = "IDENTITY.JWT.SECRET"
    world.reply(
        "anthropic_exchange",
        httpx.Response(400, json={"error": {"type": "invalid_request_error", "message": f"bad assertion {secret} " + "x" * 500}}),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.exchange_anthropic(c, anthropic_config(), secret))
    assert secret not in caught.value.message
    assert secret not in str(caught.value)
    assert len(caught.value.message) <= 200


# Not shaped like a JWT or a key, so only the piece-by-piece removal can catch it.
OPAQUE = "opaque/" + "".join(chr(97 + (i * 7) % 26) + str(i % 10) for i in range(40))


def holds_a_piece(text: str, secret: str, size: int = providers.PIECE) -> bool:
    return any(secret[i : i + size] in text for i in range(len(secret) - size + 1))


@pytest.mark.parametrize(
    "echo",
    [OPAQUE[:60], OPAQUE[10:70], OPAQUE[-40:], OPAQUE[20 : 20 + providers.PIECE], OPAQUE.upper()[:5] + OPAQUE[5:]],
)
def test_exchange_error_text_never_repeats_part_of_the_token(world, echo):
    world.reply(
        "anthropic_exchange",
        httpx.Response(400, json={"error": {"type": "invalid_request_error", "message": f"bad assertion: {echo} (end)"}}),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.exchange_anthropic(c, anthropic_config(), OPAQUE))
    assert not holds_a_piece(caught.value.message, OPAQUE)
    assert caught.value.message.startswith("bad assertion: ")
    assert caught.value.message.endswith("(end)")
    assert providers.REMOVED in caught.value.message


@pytest.mark.parametrize(
    "reply",
    [
        # OAuth style: the token cut short in the `error` string
        {"error": OPAQUE[:79], "error_description": OPAQUE[:79]},
        # API style: in `code`, and in `type`
        {"error": {"code": OPAQUE[:79], "message": OPAQUE}},
        {"error": {"type": OPAQUE[3:60], "message": "x"}},
    ],
)
def test_exchange_error_kind_never_repeats_the_token(world, reply):
    world.reply("openai_exchange", httpx.Response(400, json=reply, headers={"x-request-id": OPAQUE}))
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.exchange_openai(c, openai_config(), OPAQUE))
    shown = json.dumps(caught.value.as_detail()) + str(caught.value)
    assert not holds_a_piece(shown, OPAQUE)


def test_error_text_drops_anything_shaped_like_a_credential(world):
    # Not the token we sent: somebody else's, echoed by the provider.
    jwt_like = "eyJhbGciOiJSUzI1NiJ9" + "." + "eyJzdWIiOiJ4In0" + "." + "c2lnbmF0dXJl"
    key_like = "sk-" + "FAKE0123456789abcdef"
    world.reply(
        "anthropic_call",
        httpx.Response(
            401,
            json={"error": {"type": key_like, "message": f"saw {jwt_like} and {key_like} and {jwt_like[:30]}"}},
        ),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    shown = json.dumps(caught.value.as_detail())
    assert "eyJ" not in shown
    assert "sk-" not in shown
    assert "c2lnbmF0dXJl" not in shown
    assert caught.value.message == "saw [removed] and [removed] and [removed]"


def test_error_kind_keeps_plain_characters_only(world):
    world.reply(
        "anthropic_call",
        httpx.Response(400, json={"error": {"type": "bad <b>type</b>\n" + "x" * 300, "message": "m"}}),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    assert len(caught.value.kind) <= 80
    assert caught.value.kind.startswith("badbtypeb")
    assert caught.value.kind.replace("x", "") == "badbtypeb"


@pytest.mark.parametrize(
    ("given", "kept"),
    [(600, 600), (True, None), (False, None), ("600", None), (1.5, None), (None, None)],
)
def test_exchange_lifetime_must_be_a_whole_number(world, given, kept):
    world.reply("anthropic_exchange", httpx.Response(200, json={"access_token": ANTHROPIC_ACCESS, "expires_in": given}))
    result = run(world, lambda c: providers.exchange_anthropic(c, anthropic_config(), "J"))
    assert result.expires_in is kept or result.expires_in == kept
    assert not isinstance(result.expires_in, bool)


def test_provider_names_are_cut_short_and_cleaned(world):
    world.reply(
        "anthropic_exchange",
        httpx.Response(200, json={"access_token": OPAQUE, "scope": f"scope<>\n {OPAQUE} " + "s" * 300}),
    )
    result = run(world, lambda c: providers.exchange_anthropic(c, anthropic_config(), "J"))
    assert len(result.scope) <= 80
    assert "<" not in result.scope and "\n" not in result.scope
    assert not holds_a_piece(result.scope, OPAQUE)

    stream = sse(
        {"type": "message_start", "message": {"model": "m" * 300, "usage": {}}},
        {"type": "message_delta", "delta": {"stop_reason": "r" * 300}},
        {"type": "message_stop"},
    )
    world.reply("anthropic_call", httpx.Response(200, content=stream, headers={"request-id": "q" * 300}))
    result = run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    assert result["model"] == "m" * 80
    assert result["stop_reason"] == "r" * 80
    assert result["request_id"] == "q" * 80

    stream = sse({"type": "response.completed", "response": {"model": 7, "usage": {"input_tokens": True}}})
    world.reply("openai_call", httpx.Response(200, content=stream))
    result = run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))
    assert result["model"] is None
    assert result["usage"] == {}


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        (httpx.Response(200, text="<html>"), "reply_unreadable"),
        (httpx.Response(200, json=["list"]), "reply_unreadable"),
        (httpx.Response(200, json={"token_type": "Bearer"}), "no_access_token"),
        (httpx.Response(502, text="bad gateway"), "http_error"),
        (httpx.ConnectTimeout("slow"), "unreachable"),
    ],
)
def test_anthropic_exchange_odd_replies(world, reply, kind):
    world.reply("anthropic_exchange", reply)
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.exchange_anthropic(c, anthropic_config(), "J"))
    assert caught.value.stage == "exchange"
    assert caught.value.kind == kind


def test_exchanged_token_is_not_shown_by_repr():
    shown = repr(providers.Exchanged(access_token="SECRET", expires_in=60, scope=None))
    assert "SECRET" not in shown


# ------------------------------------------------------------ Anthropic call


def test_anthropic_call_sends_a_tiny_streamed_request(world):
    result = run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))

    (request,) = world.requests_to("anthropic_call")
    assert request.headers["authorization"] == f"Bearer {ANTHROPIC_ACCESS}"
    assert request.headers["anthropic-version"] == "2026-10-21"
    assert "x-api-key" not in request.headers
    assert body_of(request) == {
        "model": "claude-test-model",
        "max_tokens": 16,
        "stream": True,
        "messages": [{"role": "user", "content": providers.PROMPT}],
    }
    assert result["model"] == "claude-test-model"
    assert result["stop_reason"] == "end_turn"
    # output_tokens comes from the last message_delta, not message_start
    assert result["usage"] == {"input_tokens": 14, "output_tokens": 4}
    assert result["request_id"] == "req_a1"
    for name in ("ttfb_ms", "first_event_ms", "first_text_ms", "total_ms"):
        assert isinstance(result[name], int) and result[name] >= 0
    assert REPLY_TEXT not in json.dumps(result)


def test_anthropic_call_refused_by_spend_limit(world):
    world.reply(
        "anthropic_call",
        httpx.Response(
            400,
            json={"type": "error", "error": {"type": "invalid_request_error", "message": "You have reached your specified workspace API usage limits."}},
            headers={"request-id": "req_limit"},
        ),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    assert caught.value.stage == "call"
    assert caught.value.status == 400
    assert caught.value.kind == "invalid_request_error"
    assert caught.value.request_id == "req_limit"


def test_anthropic_call_error_event_in_the_stream(world):
    world.reply(
        "anthropic_call",
        httpx.Response(200, content=sse({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    assert caught.value.kind == "overloaded_error"


def test_anthropic_call_stream_cut_short(world):
    cut = sse({"type": "message_start", "message": {"usage": {"input_tokens": 3}}})
    world.reply("anthropic_call", httpx.Response(200, content=cut))
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    assert caught.value.kind == "stream_ended_early"


def test_anthropic_call_unreachable(world):
    world.reply("anthropic_call", httpx.ReadTimeout("slow"))
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    assert (caught.value.stage, caught.value.status, caught.value.kind) == ("call", None, "unreachable")


def test_anthropic_call_ignores_lines_it_cannot_read(world):
    noisy = b": comment\n\ndata: {not json\n\ndata: [1,2]\n\n" + sse({"type": "message_stop"})
    world.reply("anthropic_call", httpx.Response(200, content=noisy))
    result = run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))
    assert result["usage"] == {}
    assert result["first_text_ms"] is None


# ------------------------------------------- Anthropic call, picture + schema


def rich_stream(*pieces: str, stop_reason: str = "end_turn") -> httpx.Response:
    events = [
        {
            "type": "message_start",
            "message": {"model": "claude-test-model", "usage": {"input_tokens": 90}},
        },
        *(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": p}}
            for p in pieces
        ),
        {"type": "message_delta", "delta": {"stop_reason": stop_reason}, "usage": {"output_tokens": 9}},
        {"type": "message_stop"},
    ]
    return httpx.Response(
        200, content=sse(*events), headers={"content-type": "text/event-stream"}
    )


def rich_call(world):
    return run(
        world,
        lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS, rich=True),
    )


def test_the_probe_picture_is_a_real_png():
    png = providers.solid_png()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert png[12:16] == b"IHDR" and png[-8:-4] == b"IEND"
    assert int.from_bytes(png[16:20], "big") == 64 and int.from_bytes(png[20:24], "big") == 64
    assert len(png) < 400


def test_rich_call_sends_a_picture_and_a_schema(world):
    world.reply("anthropic_call", rich_stream('{"col', 'our": "red"}'))

    result = rich_call(world)

    (request,) = world.requests_to("anthropic_call")
    body = body_of(request)
    assert body["stream"] is True
    assert body["max_tokens"] == providers.RICH_MAX_TOKENS
    image, text = body["messages"][0]["content"]
    assert image == {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": providers.RICH_IMAGE_B64,
        },
    }
    assert text == {"type": "text", "text": providers.RICH_PROMPT}
    assert body["output_config"] == {
        "format": {"type": "json_schema", "schema": providers.RICH_SCHEMA}
    }
    assert providers.RICH_SCHEMA["additionalProperties"] is False
    assert result["image_sent"] is True
    assert result["structured_valid"] is True
    assert result["answer_correct"] is True
    # the reply itself is never returned
    assert "colour" not in json.dumps(result)


@pytest.mark.parametrize(
    "pieces, stop_reason, valid, right",
    [
        (('{"colour": "blue"}',), "end_turn", True, False),
        (('{"colour": "purple"}',), "end_turn", False, False),
        (('{"colour": "red", "why": "x"}',), "end_turn", False, False),
        (('["red"]',), "end_turn", False, False),
        (("red",), "end_turn", False, False),
        ((), "end_turn", False, False),
        (('{"colour": "red"}',), "max_tokens", False, False),
        (('{"colour": "red"}',), "refusal", False, False),
        (('{"colour": "red"}',), "schema_enforcement_failed", False, False),
        (('{"colour": "red"}', " " * 3000), "end_turn", False, False),
    ],
)
def test_rich_call_judges_the_reply(world, pieces, stop_reason, valid, right):
    world.reply("anthropic_call", rich_stream(*pieces, stop_reason=stop_reason))

    result = rich_call(world)

    assert result["structured_valid"] is valid
    assert result["answer_correct"] is right


def test_plain_call_reports_nothing_about_a_schema(world):
    result = run(world, lambda c: providers.call_anthropic(c, anthropic_config(), ANTHROPIC_ACCESS))

    assert "structured_valid" not in result and "image_sent" not in result
    (request,) = world.requests_to("anthropic_call")
    assert "output_config" not in body_of(request)


# ------------------------------------------------------------ OpenAI exchange


def test_openai_exchange_sends_the_documented_body(world):
    result = run(world, lambda c: providers.exchange_openai(c, openai_config(), "IDENTITY.JWT.X"))

    assert result.access_token == OPENAI_ACCESS
    assert result.expires_in == 3600
    assert result.scope == "api.model.request"
    (request,) = world.requests_to("openai_exchange")
    assert request.method == "POST"
    assert str(request.url) == "https://auth.openai.test/oauth/token"
    assert request.headers["content-type"] == "application/json"
    assert body_of(request) == {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "subject_token": "IDENTITY.JWT.X",
        "identity_provider_id": "idp_test",
        "service_account_id": "sa_test",
    }


@pytest.mark.parametrize(
    ("reply", "kind", "message"),
    [
        # OAuth style
        (httpx.Response(400, json={"error": "invalid_grant", "error_description": "no mapping"}), "invalid_grant", "no mapping"),
        # OpenAI API style
        (httpx.Response(401, json={"error": {"message": "bad token", "type": "invalid_request_error", "code": "invalid_subject_token"}}), "invalid_subject_token", "bad token"),
        (httpx.Response(500, text="oops"), "http_error", ""),
        (httpx.Response(400, json={"error": None}), "http_error", ""),
    ],
)
def test_openai_exchange_refused(world, reply, kind, message):
    world.reply("openai_exchange", reply)
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.exchange_openai(c, openai_config(), "J"))
    assert caught.value.stage == "exchange"
    assert caught.value.kind == kind
    assert caught.value.message == message


def test_openai_exchange_unreachable(world):
    world.reply("openai_exchange", httpx.ConnectError("down"))
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.exchange_openai(c, openai_config(), "J"))
    assert caught.value.kind == "unreachable"


# --------------------------------------------------------------- OpenAI call


def test_openai_call_sends_a_tiny_streamed_request(world):
    result = run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))

    (request,) = world.requests_to("openai_call")
    assert request.headers["authorization"] == f"Bearer {OPENAI_ACCESS}"
    assert body_of(request) == {
        "model": "gpt-test-model",
        "input": providers.PROMPT,
        "max_output_tokens": 16,
        "stream": True,
        "store": False,
    }
    assert result["model"] == "gpt-test-model"
    assert result["status"] == "completed"
    assert result["usage"] == {
        "input_tokens": 12,
        "output_tokens": 3,
        "total_tokens": 15,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
    }
    assert result["request_id"] == "req_o1"
    assert isinstance(result["first_text_ms"], int)
    assert REPLY_TEXT not in json.dumps(result)


def test_openai_call_incomplete_still_counts(world):
    stream = sse(
        {
            "type": "response.incomplete",
            "response": {"model": "gpt-test-model", "usage": {"input_tokens": 9, "output_tokens": 16, "total_tokens": 25}},
        }
    )
    world.reply("openai_call", httpx.Response(200, content=stream))
    result = run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))
    assert result["status"] == "incomplete"
    assert result["usage"]["total_tokens"] == 25
    assert result["first_text_ms"] is None


def test_openai_call_refused_by_spend_limit(world):
    world.reply(
        "openai_call",
        httpx.Response(
            429,
            json={"error": {"message": "limit reached", "type": "insufficient_quota", "code": "project_spend_limit_exceeded"}},
            headers={"x-request-id": "req_limit"},
        ),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))
    assert caught.value.as_detail() == {
        "stage": "call",
        "status": 429,
        "error": "project_spend_limit_exceeded",
        "message": "limit reached",
        "request_id": "req_limit",
    }


@pytest.mark.parametrize(
    ("event", "kind"),
    [
        ({"type": "response.failed", "response": {"error": {"code": "server_error", "message": "boom"}}}, "server_error"),
        ({"type": "response.failed", "response": {}}, "response_failed"),
        ({"type": "error", "code": "rate_limit_exceeded", "message": "slow down"}, "rate_limit_exceeded"),
        ({"type": "error"}, "stream_error"),
    ],
)
def test_openai_call_failure_events(world, event, kind):
    world.reply("openai_call", httpx.Response(200, content=sse(event)))
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))
    assert caught.value.kind == kind


def test_openai_call_stream_cut_short(world):
    cut = sse({"type": "response.created", "response": {}})
    world.reply("openai_call", httpx.Response(200, content=cut))
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))
    assert caught.value.kind == "stream_ended_early"


def test_openai_call_error_text_never_repeats_the_access_token(world):
    world.reply(
        "openai_call",
        httpx.Response(401, json={"error": {"message": f"Incorrect token: {OPENAI_ACCESS}", "code": "invalid_api_key"}}),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))
    assert OPENAI_ACCESS not in caught.value.message


# ------------------------------------------------------- OpenAI call, padded


def test_padding_is_made_up_numbers_and_capped():
    assert providers.padding(0, 5) == ""
    assert providers.padding(-3, 5) == ""
    text = providers.padding(3, 5)
    assert text.split() == ["5", "7924", "15843"]
    assert len(providers.padding(10**9, 1).split()) == providers.MAX_PAD_WORDS
    # a different nonce gives a different beginning, so nothing is cached
    assert providers.padding(50, 1)[:20] != providers.padding(50, 2)[:20]


def test_openai_call_can_be_padded(world):
    run(
        world,
        lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS, pad_words=4, nonce=9),
    )

    (request,) = world.requests_to("openai_call")
    sent = body_of(request)["input"]
    assert sent.startswith(providers.padding(4, 9))
    assert sent.endswith(providers.PROMPT)
    assert body_of(request)["store"] is False


def test_openai_error_event_with_a_nested_error(world):
    world.reply(
        "openai_call",
        httpx.Response(
            200,
            content=sse(
                {
                    "type": "error",
                    "error": {"code": "insufficient_quota", "message": "limit reached"},
                }
            ),
            headers={"content-type": "text/event-stream"},
        ),
    )
    with pytest.raises(providers.ProviderError) as caught:
        run(world, lambda c: providers.call_openai(c, openai_config(), OPENAI_ACCESS))

    assert caught.value.kind == "insufficient_quota"
    assert caught.value.message == "limit reached"
