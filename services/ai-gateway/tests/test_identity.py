"""The managed identity token fetch, against a fake token endpoint."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from conftest import CLIENT_ID, FULL_ENV, IDENTITY_HEADER, OBJECT_ID, TENANT_ID, make_jwt
from service import identity

AUD_ID = "44444444-4444-4444-4444-444444444444"

ENV = {k: FULL_ENV[k] for k in ("IDENTITY_ENDPOINT", "IDENTITY_HEADER", "AZURE_CLIENT_ID")}


def fetch(world, audience="api://some-audience", env=None):
    async def run():
        async with world.client() as client:
            return await identity.fetch_identity_token(client, audience, ENV if env is None else env)

    return asyncio.run(run())


def test_fetch_sends_the_documented_request(world):
    token = fetch(world)

    assert token == world.identity_token
    (request,) = world.seen
    assert request.method == "GET"
    assert request.url.path == "/msi/token"
    assert dict(request.url.params) == {
        "api-version": "2019-08-01",
        "resource": "api://some-audience",
        "client_id": CLIENT_ID,
    }
    assert request.headers["X-IDENTITY-HEADER"] == IDENTITY_HEADER


@pytest.mark.parametrize(
    ("drop", "reason"),
    [
        ("IDENTITY_ENDPOINT", "identity_endpoint_not_set"),
        ("IDENTITY_HEADER", "identity_endpoint_not_set"),
        ("AZURE_CLIENT_ID", "client_id_not_set"),
    ],
)
def test_fetch_needs_each_setting(world, drop, reason):
    env = {k: v for k, v in ENV.items() if k != drop}
    with pytest.raises(identity.IdentityError) as caught:
        fetch(world, env=env)
    assert caught.value.reason == reason
    assert world.seen == []  # nothing was sent


def test_fetch_needs_an_audience(world):
    with pytest.raises(identity.IdentityError) as caught:
        fetch(world, audience="")
    assert caught.value.reason == "audience_not_set"


def test_fetch_reports_a_refusal_without_the_reply_text(world):
    world.reply(
        "identity",
        httpx.Response(400, json={"error": "invalid_resource", "error_description": "AADSTS50001 secret-ish text"}),
    )
    with pytest.raises(identity.IdentityError) as caught:
        fetch(world)
    assert caught.value.reason == "identity_endpoint_refused"
    assert caught.value.status == 400
    assert "AADSTS" not in str(caught.value)


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"token_type": "Bearer"}),
        httpx.Response(200, json={"access_token": ""}),
        httpx.Response(200, json=["a list"]),
    ],
)
def test_fetch_rejects_an_unreadable_reply(world, reply):
    world.reply("identity", reply)
    with pytest.raises(identity.IdentityError) as caught:
        fetch(world)
    assert caught.value.reason == "identity_reply_unreadable"


@pytest.mark.parametrize("endpoint", ["http://identity.test:port/msi/token", "http://[::1/msi/token"])
def test_fetch_reports_a_malformed_endpoint_setting(world, endpoint):
    # httpx raises InvalidURL for these, which is not one of its HTTPErrors.
    with pytest.raises(identity.IdentityError) as caught:
        fetch(world, env={**ENV, "IDENTITY_ENDPOINT": endpoint})
    assert caught.value.reason == "identity_endpoint_unreachable"
    assert world.seen == []


def test_fetch_keeps_a_query_the_endpoint_already_has(world):
    fetch(world, env={**ENV, "IDENTITY_ENDPOINT": "http://identity.test/msi/token?foo=1"})
    params = dict(world.seen[0].url.params)
    assert params["foo"] == "1"
    assert params["resource"] == "api://some-audience"
    assert params["client_id"] == CLIENT_ID


def test_fetch_reports_an_unreachable_endpoint(world):
    world.reply("identity", httpx.ConnectError("refused"))
    with pytest.raises(identity.IdentityError) as caught:
        fetch(world)
    assert caught.value.reason == "identity_endpoint_unreachable"
    assert caught.value.status is None


def test_describe_gives_names_and_three_values_only():
    described = identity.describe_token(make_jwt())

    assert described == {
        "claim_names": ["aud", "azp", "exp", "iat", "iss", "oid", "sub", "tid", "ver"],
        "header_names": ["alg", "kid", "typ"],
        "iss_host": "login.microsoftonline.com",
        "ver": "2.0",
        "lifetime_seconds": 86400,
        "has_jti": False,
        # the shape of `aud` and the name of the client ID claim, never a value
        "aud_form": "guid",
        "aud_is": None,
        "client_id_claim": "azp",
    }
    text = repr(described)
    for private in (OBJECT_ID, TENANT_ID, CLIENT_ID, AUD_ID):
        assert private not in text


@pytest.mark.parametrize(
    ("aud", "asked_for", "form", "compared"),
    [
        (AUD_ID, f"api://{AUD_ID}", "guid", "requested_audience_without_api_prefix"),
        (AUD_ID, AUD_ID, "guid", "requested_audience"),
        (f"api://{AUD_ID}", f"api://{AUD_ID}", "api_uri", "requested_audience"),
        (AUD_ID, "api://something-else", "guid", "something_else"),
        ("https://management.azure.com/", "api://x", "other", "something_else"),
        (["a", "list"], "api://x", "other", None),
        (AUD_ID, None, "guid", None),
    ],
)
def test_describe_gives_the_shape_of_aud_not_its_value(aud, asked_for, form, compared):
    described = identity.describe_token(make_jwt(aud=aud), asked_for)
    assert described["aud_form"] == form
    assert described["aud_is"] == compared
    assert AUD_ID not in repr(described)


def test_describe_copes_with_a_token_that_has_no_aud():
    described = identity.describe_token(make_jwt({"sub": "x"}), "api://x")
    assert described["aud_form"] is None
    assert described["aud_is"] is None
    assert described["client_id_claim"] is None


def test_describe_names_the_version_1_client_id_claim():
    described = identity.describe_token(make_jwt({"appid": CLIENT_ID, "ver": "1.0"}))
    assert described["client_id_claim"] == "appid"
    assert CLIENT_ID not in repr(described)


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": float("inf"), "iat": 1},
        {"exp": float("nan"), "iat": 1},
        {"exp": True, "iat": False},
        {"exp": "10", "iat": 1},
    ],
)
def test_describe_does_not_crash_on_odd_times(claims):
    assert identity.describe_token(make_jwt(claims))["lifetime_seconds"] is None


@pytest.mark.parametrize("iss", ["https://[bad", 7, ["x"], ""])
def test_describe_does_not_crash_on_an_odd_issuer(iss):
    assert identity.describe_token(make_jwt({"iss": iss}))["iss_host"] is None


def test_describe_notices_a_jti_claim():
    described = identity.describe_token(make_jwt(jti="abc"))
    assert described["has_jti"] is True
    assert "jti" in described["claim_names"]


def test_describe_copes_with_missing_claims():
    described = identity.describe_token(make_jwt({"sub": "x", "exp": 10}))
    assert described["iss_host"] is None
    assert described["ver"] is None
    assert described["lifetime_seconds"] is None


@pytest.mark.parametrize("bad", ["", "only.two", "a.b.c.d", "!!!.###.sig", "W10.W10.sig"])
def test_describe_rejects_what_is_not_a_jwt(bad):
    # "W10" is base64 for "[]": valid JSON, but not an object.
    with pytest.raises(identity.IdentityError) as caught:
        identity.describe_token(bad)
    assert caught.value.reason == "token_not_a_jwt"
