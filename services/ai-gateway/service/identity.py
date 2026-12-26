"""Fetch the container's managed identity token, and describe it safely.

On Azure Container Apps the platform sets two environment variables:

- IDENTITY_ENDPOINT: a local address that hands out tokens
- IDENTITY_HEADER:   a value that must be sent back in X-IDENTITY-HEADER

A token is requested with GET, api-version=2019-08-01, resource=<audience>,
and client_id=<the user-assigned identity's client id>. The client id is
always sent, so the request can never fall back to another identity.

Source: Microsoft's managed identity page for App Service / Container Apps,
and Anthropic's "Use WIF with Microsoft Entra ID" guide, which shows the same
request.

Nothing in this module logs or returns a token.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

API_VERSION = "2019-08-01"


class IdentityError(Exception):
    """The identity token could not be fetched or read.

    `reason` is a short fixed word for the caller. `status` is the HTTP
    status from the token endpoint, when there was one. Neither holds any
    part of a token or of the endpoint's reply.
    """

    def __init__(self, reason: str, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


async def fetch_identity_token(
    client: httpx.AsyncClient,
    audience: str,
    env: Mapping[str, str] | None = None,
) -> str:
    """Return the managed identity token (a JWT) for `audience`.

    `audience` is the `resource` value, normally `api://<app id>` of the
    audience app registration.
    """
    env = os.environ if env is None else env
    endpoint = env.get("IDENTITY_ENDPOINT", "")
    header = env.get("IDENTITY_HEADER", "")
    client_id = env.get("AZURE_CLIENT_ID", "")
    if not endpoint or not header:
        # Not running on Container Apps, or no identity is attached.
        raise IdentityError("identity_endpoint_not_set")
    if not client_id:
        raise IdentityError("client_id_not_set")
    if not audience:
        raise IdentityError("audience_not_set")

    try:
        # Added to whatever query the endpoint already carries. Microsoft
        # documents none, but passing `params=` would silently drop one.
        url = httpx.URL(endpoint).copy_merge_params(
            {
                "api-version": API_VERSION,
                "resource": audience,
                "client_id": client_id,
            }
        )
        response = await client.get(url, headers={"X-IDENTITY-HEADER": header})
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        # InvalidURL is not an HTTPError: a malformed IDENTITY_ENDPOINT.
        raise IdentityError("identity_endpoint_unreachable") from exc

    if response.status_code != 200:
        raise IdentityError("identity_endpoint_refused", response.status_code)
    try:
        token = response.json()["access_token"]
    except (ValueError, KeyError, TypeError) as exc:
        raise IdentityError("identity_reply_unreadable", 200) from exc
    if not isinstance(token, str) or not token:
        raise IdentityError("identity_reply_unreadable", 200)
    return token


def _decode_part(part: str) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
        value = json.loads(raw)
    except (binascii.Error, ValueError) as exc:
        raise IdentityError("token_not_a_jwt") from exc
    if not isinstance(value, dict):
        raise IdentityError("token_not_a_jwt")
    return value


_GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _aud_form(aud: Any) -> str | None:
    """The shape of the `aud` claim, never its value."""
    if aud is None:
        return None
    if not isinstance(aud, str):
        return "other"
    if _GUID.fullmatch(aud):
        return "guid"
    if aud.startswith("api://"):
        return "api_uri"
    return "other"


def _aud_is(aud: Any, audience: str | None) -> str | None:
    """How `aud` compares with the audience the token was asked for."""
    if not audience or not isinstance(aud, str):
        return None
    if aud == audience:
        return "requested_audience"
    if audience.startswith("api://") and aud == audience[len("api://") :]:
        return "requested_audience_without_api_prefix"
    return "something_else"


def describe_token(token: str, audience: str | None = None) -> dict[str, Any]:
    """Say what a JWT looks like without giving away what it holds.

    Returns the claim NAMES, and only these values: the host of `iss`,
    `ver`, and the lifetime (`exp` minus `iat`) in seconds. Whether a `jti`
    claim is present is called out because Anthropic treats a token that has
    one as single use.

    `aud` is the value the owner must type into each provider's rule, so its
    shape is reported without the value itself: `aud_form` is "guid" (a bare
    client ID), "api_uri" (api://...) or "other", and `aud_is` says whether
    it equals the `audience` that was asked for, that audience without its
    api:// prefix, or something else. `client_id_claim` names the claim that
    holds the caller's client ID: "azp" on version 2 tokens, "appid" on
    version 1.

    The signature is not checked here. The providers check it; this is only
    a description for a person to read.
    """
    parts = token.split(".")
    if len(parts) != 3:
        raise IdentityError("token_not_a_jwt")
    header = _decode_part(parts[0])
    claims = _decode_part(parts[1])

    # A token can hold anything. A value that cannot be read is reported
    # as None; it must never crash the probe.
    iss = claims.get("iss")
    try:
        iss_host = urlsplit(iss).hostname if isinstance(iss, str) else None
    except ValueError:
        iss_host = None

    exp, iat = claims.get("exp"), claims.get("iat")
    lifetime = None
    if _is_number(exp) and _is_number(iat):
        try:
            lifetime = int(exp - iat)
        except (ValueError, OverflowError):  # NaN or Infinity
            lifetime = None

    ver = claims.get("ver")
    aud = claims.get("aud")
    client_id_claim = next((name for name in ("azp", "appid") if name in claims), None)
    return {
        "claim_names": sorted(str(name) for name in claims),
        "header_names": sorted(str(name) for name in header),
        "iss_host": iss_host,
        "ver": ver if isinstance(ver, str) else None,
        "lifetime_seconds": lifetime,
        "has_jti": "jti" in claims,
        "aud_form": _aud_form(aud),
        "aud_is": _aud_is(aud, audience),
        "client_id_claim": client_id_claim,
    }


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
