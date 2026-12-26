"""Swap the Azure identity token for a short-lived provider token, and make
one tiny model call with it. No API key is involved anywhere.

Both exchanges are plain HTTP requests, written out here so each step can be
timed by itself and tested against a fake provider.

Anthropic (docs: "Workload Identity Federation" and "WIF reference"):
    POST {base}/v1/oauth/token   JSON body, grant type jwt-bearer
    POST {base}/v1/messages      Authorization: Bearer <token>, anthropic-version

OpenAI (docs: "Workload identity token exchange" and the Responses reference):
    POST https://auth.openai.com/oauth/token   JSON body, grant type token-exchange
    POST {base}/responses                      Authorization: Bearer <token>

Rules kept by this module:
- No token is ever logged, returned to the caller of a probe, or put in an
  exception. Error text from a provider is cut short. Before it is kept, the
  token we sent is removed from it: the whole token, any piece of it 16
  characters or longer, and anything else shaped like a credential. A piece
  shorter than 16 characters could still pass; that is the limit of this.
- A token is only ever sent to the provider's own host, over https. The
  address settings cannot point anywhere else (see _checked_url).
- The model's reply text is read only to notice when the first word arrives.
  It is not kept. The "rich" Claude probe also checks the reply against its
  schema, and returns two yes/no answers about it, never the text.
"""

from __future__ import annotations

import base64
import json
import re
import struct
import time
import zlib
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

ANTHROPIC_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
OPENAI_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
OPENAI_SUBJECT_TYPE = "urn:ietf:params:oauth:token-type:jwt"

# The one question each probe asks. Short on purpose: the point is to prove
# sign-in and billing, not to get a useful answer.
PROMPT = "Reply with the single word: ok"

# OpenAI's Responses API refuses max_output_tokens below 16.
MIN_OUTPUT_TOKENS = 16

# The "rich" Claude probe: one image in, one reply that must follow a schema.
# This is the shape of the iPhone apps' real calls (a photo, a typed answer).
# The picture is made here, a plain red square, so nothing real is ever sent.
RICH_PROMPT = "What is the main colour of this picture?"
RICH_COLOUR = "red"
RICH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "colour": {
            "type": "string",
            "enum": ["red", "green", "blue", "yellow", "black", "white"],
        }
    },
    "required": ["colour"],
    "additionalProperties": False,
}
# Room for the model to think before it answers. Still a fraction of a cent.
RICH_MAX_TOKENS = 1024
# Never read more of a reply than this. A valid answer is about 16 characters.
RICH_REPLY_LIMIT = 2000


def _chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))


def solid_png(size: int = 64, rgb: tuple[int, int, int] = (220, 30, 30)) -> bytes:
    """A square PNG of one colour, built from nothing but the standard library."""
    row = b"\x00" + bytes(rgb) * size
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(row * size, 9))
        + _chunk(b"IEND", b"")
    )


RICH_IMAGE_B64 = base64.b64encode(solid_png()).decode("ascii")


def _rich_answer(text: str) -> tuple[bool, bool]:
    """(the reply follows the schema, the colour is the right one)."""
    try:
        data = json.loads(text)
    except ValueError:
        return False, False
    if not isinstance(data, dict) or set(data) != {"colour"}:
        return False, False
    colour = data["colour"]
    if colour not in RICH_SCHEMA["properties"]["colour"]["enum"]:
        return False, False
    return True, colour == RICH_COLOUR


# The only hosts a token may be sent to. ANTHROPIC_BASE_URL, OPENAI_TOKEN_URL
# and OPENAI_BASE_URL may change the path, never the host or the scheme, so a
# wrong or hostile setting cannot send a token somewhere else. The tests add
# their fake hosts to these sets; nothing in the deployed service can.
ANTHROPIC_HOSTS = frozenset({"api.anthropic.com"})
OPENAI_TOKEN_HOSTS = frozenset({"auth.openai.com"})
OPENAI_API_HOSTS = frozenset({"api.openai.com"})
# One name for each Foundry account.
_FOUNDRY_HOST = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\.openai\.azure\.com")
FOUNDRY_TEST_HOSTS: frozenset[str] = frozenset()  # only the offline tests add to it
# What the Azure token must be for (Microsoft Learn: scope https://ai.azure.com/.default).
FOUNDRY_RESOURCE = "https://ai.azure.com"


def split_model(model: str) -> tuple[str, str]:
    """(lab, the lab's own name for the model). Only Claude has no lab in front."""
    lab, slash, name = model.partition("/")
    return (lab, name) if slash else ("anthropic", model)


class ConfigError(Exception):
    """Required environment variables are not set, or hold a value that is
    not allowed. Carries the variables' names only, never their values."""

    def __init__(self, missing: list[str], invalid: list[str] | None = None) -> None:
        self.missing = missing
        self.invalid = invalid or []
        super().__init__(
            "missing: " + ", ".join(self.missing) + "; invalid: " + ", ".join(self.invalid)
        )


class ProviderError(Exception):
    """A provider refused a step, or could not be reached.

    stage:      "exchange" or "call"
    status:     HTTP status, or None when there was no reply
    kind:       the provider's own error type or code, or a fixed word of ours
    message:    the provider's message, shortened and with tokens removed
    request_id: the provider's request ID header, for a support query
    """

    def __init__(
        self,
        stage: str,
        status: int | None,
        kind: str,
        message: str = "",
        request_id: str | None = None,
    ) -> None:
        super().__init__(f"{stage}: {kind}")
        self.stage = stage
        self.status = status
        self.kind = kind
        self.message = message
        self.request_id = request_id

    def as_detail(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "status": self.status,
            "error": self.kind,
            "message": self.message,
            "request_id": self.request_id,
        }


@dataclass(frozen=True)
class Exchanged:
    """The useful parts of a token exchange reply."""

    access_token: str
    expires_in: int | None
    scope: str | None

    def __repr__(self) -> str:  # keep the token out of logs and tracebacks
        return f"Exchanged(expires_in={self.expires_in!r}, scope={self.scope!r})"


def _require(env: Mapping[str, str], names: list[str]) -> None:
    missing = [name for name in names if not env.get(name)]
    if missing:
        raise ConfigError(missing)


def _checked_url(
    env: Mapping[str, str], name: str, default: str, hosts: frozenset[str], invalid: list[str]
) -> str:
    """Return the address from `name`, or the default.

    It must be https, on the standard port, with no user name, password,
    query or fragment, and on one of `hosts`. Otherwise the setting's name is
    added to `invalid`. Only the path can differ from the default.
    """
    value = env.get(name) or default
    try:
        parts = urlsplit(value)
        ok = (
            parts.scheme == "https"
            and parts.hostname in hosts
            and parts.port in (None, 443)
            and parts.username is None
            and parts.password is None
            and not parts.query
            and not parts.fragment
        )
    except ValueError:
        ok = False
    if not ok:
        invalid.append(name)
    return value.rstrip("/")


def _max_tokens(env: Mapping[str, str]) -> int:
    try:
        value = int(env.get("PROBE_MAX_OUTPUT_TOKENS", ""))
    except ValueError:
        return MIN_OUTPUT_TOKENS
    return min(max(value, MIN_OUTPUT_TOKENS), 256)


@dataclass(frozen=True)
class AnthropicConfig:
    audience: str
    federation_rule_id: str
    organization_id: str
    service_account_id: str | None
    workspace_id: str | None
    model: str
    base_url: str
    version: str
    max_tokens: int

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> AnthropicConfig:
        _require(
            env,
            [
                "ANTHROPIC_WIF_AUDIENCE",
                "ANTHROPIC_FEDERATION_RULE_ID",
                "ANTHROPIC_ORGANIZATION_ID",
                "ANTHROPIC_MODEL",
            ],
        )
        invalid: list[str] = []
        base_url = _checked_url(
            env, "ANTHROPIC_BASE_URL", "https://api.anthropic.com", ANTHROPIC_HOSTS, invalid
        )
        if invalid:
            raise ConfigError([], invalid)
        return cls(
            audience=env["ANTHROPIC_WIF_AUDIENCE"],
            federation_rule_id=env["ANTHROPIC_FEDERATION_RULE_ID"],
            organization_id=env["ANTHROPIC_ORGANIZATION_ID"],
            service_account_id=env.get("ANTHROPIC_SERVICE_ACCOUNT_ID") or None,
            workspace_id=env.get("ANTHROPIC_WORKSPACE_ID") or None,
            model=env["ANTHROPIC_MODEL"],
            base_url=base_url,
            version=env.get("ANTHROPIC_VERSION") or "2026-10-21",
            max_tokens=_max_tokens(env),
        )


@dataclass(frozen=True)
class OpenAIConfig:
    audience: str
    identity_provider_id: str
    service_account_id: str
    model: str
    token_url: str
    base_url: str
    max_tokens: int

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> OpenAIConfig:
        _require(
            env,
            [
                "OPENAI_WIF_AUDIENCE",
                "OPENAI_IDENTITY_PROVIDER_ID",
                "OPENAI_SERVICE_ACCOUNT_ID",
                "OPENAI_MODEL",
            ],
        )
        invalid: list[str] = []
        token_url = _checked_url(
            env,
            "OPENAI_TOKEN_URL",
            "https://auth.openai.com/oauth/token",
            OPENAI_TOKEN_HOSTS,
            invalid,
        )
        base_url = _checked_url(
            env, "OPENAI_BASE_URL", "https://api.openai.com/v1", OPENAI_API_HOSTS, invalid
        )
        if invalid:
            raise ConfigError([], invalid)
        return cls(
            audience=env["OPENAI_WIF_AUDIENCE"],
            identity_provider_id=env["OPENAI_IDENTITY_PROVIDER_ID"],
            service_account_id=env["OPENAI_SERVICE_ACCOUNT_ID"],
            model=env["OPENAI_MODEL"],
            token_url=token_url,
            base_url=base_url,
            max_tokens=_max_tokens(env),
        )


@dataclass(frozen=True)
class FoundryConfig:
    base_url: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> FoundryConfig:
        _require(env, ["FOUNDRY_ENDPOINT"])
        try:
            host = urlsplit(env["FOUNDRY_ENDPOINT"]).hostname or ""
        except ValueError:
            host = ""
        known = _FOUNDRY_HOST.fullmatch(host) is not None or host in FOUNDRY_TEST_HOSTS
        invalid: list[str] = []
        endpoint = _checked_url(
            env, "FOUNDRY_ENDPOINT", "", frozenset({host} if known else ()), invalid
        )
        if invalid:
            raise ConfigError([], invalid)
        return cls(base_url=f"{endpoint}/openai/v1")


# ---------------------------------------------------------------- helpers


REMOVED = "[removed]"

# A piece of a token this long or longer is removed from provider text.
PIECE = 16

# Text shaped like a credential, whoever it belongs to: a JWT (or the start
# of one) and an "sk-" key.
_CREDENTIAL_SHAPES = re.compile(
    r"eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]+){0,2}|(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{8,}"
)


def _remove_pieces(text: str, secret: str) -> str:
    """Remove every run of PIECE or more characters that also appears in `secret`."""
    if len(secret) < PIECE or len(text) < PIECE:
        return text
    pieces = {secret[i : i + PIECE] for i in range(len(secret) - PIECE + 1)}
    out: list[str] = []
    i = 0
    while i < len(text):
        if text[i : i + PIECE] in pieces:
            end = i + PIECE
            # Keep going while the last PIECE characters are still from the secret.
            while end < len(text) and text[end - PIECE + 1 : end + 1] in pieces:
                end += 1
            out.append(REMOVED)
            i = end
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    # Only the start is looked at; nothing past 200 characters is ever kept.
    text = text[:4000]
    for secret in secrets:
        if secret:
            text = text.replace(secret, REMOVED)
            text = _remove_pieces(text, secret)
    return _CREDENTIAL_SHAPES.sub(REMOVED, text)


def _clean(text: Any, secrets: tuple[str, ...]) -> str:
    """Shorten provider error text and remove anything we must not repeat."""
    if not isinstance(text, str):
        return ""
    return _redact(text, secrets)[:200]


def _label(value: Any, secrets: tuple[str, ...], default: str | None = None) -> str | None:
    """A short provider-supplied name: an error code, a model, a scope.

    Goes through the same cleaner as error text, then keeps only plain
    characters and at most 80 of them.
    """
    if not isinstance(value, str) or not value:
        return default
    kept = re.sub(r"[^A-Za-z0-9_.:/ -]", "", _redact(value, secrets))[:80].strip()
    return kept or default


def _kind(value: Any, secrets: tuple[str, ...], default: str) -> str:
    """A provider's error type or code. Letters, digits, `_`, `.` and `-` only."""
    label = _label(value, secrets) or ""
    return re.sub(r"[^A-Za-z0-9_.-]", "", label) or default


def _request_id(response: httpx.Response, secrets: tuple[str, ...]) -> str | None:
    # Anthropic sends `request-id`; OpenAI sends `x-request-id`. Cleaned like
    # every other value a provider supplies.
    value = response.headers.get("request-id") or response.headers.get("x-request-id")
    return _label(value, secrets)


def _error_from_body(
    stage: str, response: httpx.Response, body: bytes, secrets: tuple[str, ...]
) -> ProviderError:
    """Turn a refused request into a ProviderError.

    Understands three shapes:
      Anthropic and OpenAI API:  {"error": {"type": ..., "code": ..., "message": ...}}
      OAuth style (RFC 6749):    {"error": "invalid_grant", "error_description": ...}
      anything else:             kind "http_error", no message
    The exact error body of OpenAI's token endpoint is not written down in
    their reference, which is why both of the first two are accepted.
    """
    kind, message = "http_error", ""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            kind = _kind(error.get("code") or error.get("type"), secrets, kind)
            message = _clean(error.get("message"), secrets)
        elif isinstance(error, str):
            kind = _kind(error, secrets, kind)
            message = _clean(data.get("error_description"), secrets)
    return ProviderError(stage, response.status_code, kind, message, _request_id(response, secrets))


async def _post_json(
    client: httpx.AsyncClient,
    stage: str,
    url: str,
    body: dict[str, Any],
    secrets: tuple[str, ...],
) -> dict[str, Any]:
    try:
        response = await client.post(url, json=body)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ProviderError(stage, None, "unreachable") from exc
    if response.status_code != 200:
        raise _error_from_body(stage, response, response.content, secrets)
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError(stage, 200, "reply_unreadable", "", _request_id(response, secrets)) from exc
    if not isinstance(data, dict):
        raise ProviderError(stage, 200, "reply_unreadable", "", _request_id(response, secrets))
    return data


def _exchanged(data: dict[str, Any]) -> Exchanged:
    token = data.get("access_token")
    if not isinstance(token, str) or not token:
        raise ProviderError("exchange", 200, "no_access_token")
    expires_in = data.get("expires_in")
    # A boolean is an int in Python; it is not a number of seconds.
    if isinstance(expires_in, bool) or not isinstance(expires_in, int):
        expires_in = None
    return Exchanged(
        access_token=token,
        expires_in=expires_in,
        scope=_label(data.get("scope"), (token,)),
    )


def _int_fields(value: Any) -> dict[str, int]:
    """Keep only the whole-number fields of a usage object."""
    if not isinstance(value, dict):
        return {}
    return {
        str(key): number
        for key, number in value.items()
        if isinstance(number, int) and not isinstance(number, bool)
    }


async def _events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Yield the JSON object of each `data:` line of a server-sent stream.

    Both providers put the event's name in the object's own "type" field,
    so the separate `event:` lines can be skipped.
    """
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _ms(start: float, end: float | None) -> int | None:
    return None if end is None else round((end - start) * 1000)


class _StreamTimes:
    """Notes when the reply started to arrive."""

    def __init__(self) -> None:
        self.start = time.perf_counter()
        self.headers: float | None = None
        self.first_event: float | None = None
        self.first_text: float | None = None

    def result(self) -> dict[str, int | None]:
        return {
            # reply headers received: the provider has accepted the call
            "ttfb_ms": _ms(self.start, self.headers),
            # first piece of the reply body
            "first_event_ms": _ms(self.start, self.first_event),
            # first word of the model's answer
            "first_text_ms": _ms(self.start, self.first_text),
            "total_ms": _ms(self.start, time.perf_counter()),
        }


# --------------------------------------------------------------- Anthropic


async def exchange_anthropic(
    client: httpx.AsyncClient, config: AnthropicConfig, identity_token: str
) -> Exchanged:
    """Trade the Azure identity token for an Anthropic access token."""
    body: dict[str, Any] = {
        "grant_type": ANTHROPIC_GRANT,
        "assertion": identity_token,
        "federation_rule_id": config.federation_rule_id,
        "organization_id": config.organization_id,
    }
    # Both are optional in the request. The workspace is required by
    # Anthropic only when the rule covers more than one workspace.
    if config.service_account_id:
        body["service_account_id"] = config.service_account_id
    if config.workspace_id:
        body["workspace_id"] = config.workspace_id
    data = await _post_json(
        client, "exchange", f"{config.base_url}/v1/oauth/token", body, (identity_token,)
    )
    return _exchanged(data)


async def call_anthropic(
    client: httpx.AsyncClient,
    config: AnthropicConfig,
    access_token: str,
    rich: bool = False,
) -> dict[str, Any]:
    """Make one tiny streamed Messages call. Returns usage and timings.

    With rich=True the call carries a picture and asks for a reply that
    follows RICH_SCHEMA, and the result says whether it did.
    """
    secrets = (access_token,)
    body: dict[str, Any] = {
        "model": config.model,
        "max_tokens": config.max_tokens,
        "stream": True,
        "messages": [{"role": "user", "content": PROMPT}],
    }
    if rich:
        body["max_tokens"] = RICH_MAX_TOKENS
        body["messages"] = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": RICH_IMAGE_B64,
                        },
                    },
                    {"type": "text", "text": RICH_PROMPT},
                ],
            }
        ]
        body["output_config"] = {"format": {"type": "json_schema", "schema": RICH_SCHEMA}}
    reply: list[str] = []
    reply_length = 0
    headers = {
        "authorization": f"Bearer {access_token}",
        "anthropic-version": config.version,
    }
    usage: dict[str, int] = {}
    model: str | None = None
    stop_reason: str | None = None
    finished = False
    request_id: str | None = None
    times = _StreamTimes()
    try:
        async with client.stream(
            "POST", f"{config.base_url}/v1/messages", json=body, headers=headers
        ) as response:
            times.headers = time.perf_counter()
            if response.status_code != 200:
                raise _error_from_body("call", response, await response.aread(), secrets)
            request_id = _request_id(response, secrets)
            async for event in _events(response):
                if times.first_event is None:
                    times.first_event = time.perf_counter()
                kind = event.get("type")
                if kind == "message_start":
                    message = event.get("message")
                    if isinstance(message, dict):
                        usage.update(_int_fields(message.get("usage")))
                        model = _label(message.get("model"), secrets, model)
                elif kind == "content_block_delta":
                    delta = event.get("delta")
                    if isinstance(delta, dict) and delta.get("type") == "text_delta":
                        if times.first_text is None:
                            times.first_text = time.perf_counter()
                        piece = delta.get("text")
                        if rich and isinstance(piece, str):
                            reply_length += len(piece)
                            if reply_length <= RICH_REPLY_LIMIT:
                                reply.append(piece)
                elif kind == "message_delta":
                    # Token counts here are running totals, so they replace
                    # the ones from message_start.
                    usage.update(_int_fields(event.get("usage")))
                    delta = event.get("delta")
                    if isinstance(delta, dict):
                        stop_reason = _label(delta.get("stop_reason"), secrets, stop_reason)
                elif kind == "message_stop":
                    finished = True
                elif kind == "error":
                    error = event.get("error")
                    error = error if isinstance(error, dict) else {}
                    raise ProviderError(
                        "call",
                        200,
                        _kind(error.get("type"), secrets, "stream_error"),
                        _clean(error.get("message"), secrets),
                        request_id,
                    )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ProviderError("call", None, "unreachable") from exc
    if not finished:
        raise ProviderError("call", 200, "stream_ended_early", "", request_id)
    result: dict[str, Any] = {
        "model": model,
        "stop_reason": stop_reason,
        "usage": usage,
        "request_id": request_id,
        **times.result(),
    }
    if rich:
        # A reply cut short, refused or too long to be an answer does not count.
        complete = stop_reason == "end_turn" and reply_length <= RICH_REPLY_LIMIT
        valid, right = _rich_answer("".join(reply)) if complete else (False, False)
        result["image_sent"] = True
        result["structured_valid"] = valid
        result["answer_correct"] = right
    return result


# ------------------------------------------------------------------ OpenAI


async def exchange_openai(
    client: httpx.AsyncClient, config: OpenAIConfig, identity_token: str
) -> Exchanged:
    """Trade the Azure identity token for an OpenAI access token."""
    body = {
        "grant_type": OPENAI_GRANT,
        "subject_token_type": OPENAI_SUBJECT_TYPE,
        "subject_token": identity_token,
        "identity_provider_id": config.identity_provider_id,
        "service_account_id": config.service_account_id,
    }
    data = await _post_json(client, "exchange", config.token_url, body, (identity_token,))
    return _exchanged(data)


def _openai_usage(value: Any) -> dict[str, int]:
    usage = _int_fields(value)
    if isinstance(value, dict):
        cached = _int_fields(value.get("input_tokens_details")).get("cached_tokens")
        reasoning = _int_fields(value.get("output_tokens_details")).get("reasoning_tokens")
        if cached is not None:
            usage["cached_tokens"] = cached
        if reasoning is not None:
            usage["reasoning_tokens"] = reasoning
    return usage


# The spend-limit proof needs calls that cost real cents, so the limit can be
# reached in a handful of them. Padding is made-up numbers, never real text.
MAX_PAD_WORDS = 40_000


def padding(words: int, nonce: int) -> str:
    """`words` made-up numbers. The nonce comes first, so no two calls share
    a beginning and the provider's prompt cache cannot make them cheaper."""
    words = min(max(words, 0), MAX_PAD_WORDS)
    if not words:
        return ""
    return " ".join(str((nonce + i * 7919) % 1_000_003) for i in range(words))


async def call_openai(
    client: httpx.AsyncClient,
    config: OpenAIConfig,
    access_token: str,
    pad_words: int = 0,
    nonce: int = 0,
) -> dict[str, Any]:
    """Make one tiny streamed Responses call. Returns usage and timings.

    pad_words adds that many made-up numbers to the question, to make the
    call cost enough for the spend-limit proof.
    """
    secrets = (access_token,)
    pad = padding(pad_words, nonce)
    body = {
        "model": config.model,
        "input": f"{pad}\n\nIgnore the numbers above. {PROMPT}" if pad else PROMPT,
        "max_output_tokens": config.max_tokens,
        "stream": True,
        # Do not keep the response at OpenAI (the default is to keep it).
        "store": False,
    }
    headers = {"authorization": f"Bearer {access_token}"}
    usage: dict[str, int] = {}
    model: str | None = None
    status: str | None = None
    request_id: str | None = None
    times = _StreamTimes()
    try:
        async with client.stream(
            "POST", f"{config.base_url}/responses", json=body, headers=headers
        ) as response:
            times.headers = time.perf_counter()
            if response.status_code != 200:
                raise _error_from_body("call", response, await response.aread(), secrets)
            request_id = _request_id(response, secrets)
            async for event in _events(response):
                if times.first_event is None:
                    times.first_event = time.perf_counter()
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    if times.first_text is None:
                        times.first_text = time.perf_counter()
                elif kind in ("response.completed", "response.incomplete"):
                    # "incomplete" is what a reasoning model returns when the
                    # tiny token limit runs out. The call was still accepted
                    # and billed, which is what this probe is proving.
                    final = event.get("response")
                    final = final if isinstance(final, dict) else {}
                    usage = _openai_usage(final.get("usage"))
                    model = _label(final.get("model"), secrets, model)
                    status = kind.removeprefix("response.")
                elif kind == "response.failed":
                    final = event.get("response")
                    error = final.get("error") if isinstance(final, dict) else None
                    error = error if isinstance(error, dict) else {}
                    raise ProviderError(
                        "call",
                        200,
                        _kind(error.get("code"), secrets, "response_failed"),
                        _clean(error.get("message"), secrets),
                        request_id,
                    )
                elif kind == "error":
                    # The reference shows code and message on the event
                    # itself. A spend-limit refusal was seen to arrive with
                    # them inside an "error" object, so both are read.
                    inner = event.get("error")
                    inner = inner if isinstance(inner, dict) else {}
                    raise ProviderError(
                        "call",
                        200,
                        _kind(
                            event.get("code") or inner.get("code") or inner.get("type"),
                            secrets,
                            "stream_error",
                        ),
                        _clean(event.get("message") or inner.get("message"), secrets),
                        request_id,
                    )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ProviderError("call", None, "unreachable") from exc
    if status is None:
        raise ProviderError("call", 200, "stream_ended_early", "", request_id)
    return {
        "model": model,
        "status": status,
        "usage": usage,
        "request_id": request_id,
        **times.result(),
    }


# -------------------------------------------------------------- Databricks

# Azure Databricks' own application ID in Microsoft Entra. The same for
# every workspace and tenant; a managed identity asks for a token for it.
DATABRICKS_RESOURCE = "2ff814a6-3304-4ab8-85cb-cd0e6f879c1d"

# A workspace address: https://adb-<digits>.<digits>.azuredatabricks.net
_DATABRICKS_HOST = re.compile(r"adb-[0-9]+\.[0-9]+\.azuredatabricks\.net")

# Extra hosts for the tests only, like the provider host sets above.
DATABRICKS_TEST_HOSTS: frozenset[str] = frozenset()


@dataclass(frozen=True)
class DatabricksConfig:
    host: str
    experiment_id: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> DatabricksConfig:
        _require(env, ["DATABRICKS_HOST", "DATABRICKS_EXPERIMENT_ID"])
        value = env["DATABRICKS_HOST"].rstrip("/")
        try:
            parts = urlsplit(value)
            ok = (
                parts.scheme == "https"
                and parts.port in (None, 443)
                and parts.username is None
                and parts.password is None
                and parts.path in ("", "/")
                and not parts.query
                and not parts.fragment
                and parts.hostname is not None
                and (
                    _DATABRICKS_HOST.fullmatch(parts.hostname) is not None
                    or parts.hostname in DATABRICKS_TEST_HOSTS
                )
            )
        except ValueError:
            ok = False
        invalid = [] if ok else ["DATABRICKS_HOST"]
        if not env["DATABRICKS_EXPERIMENT_ID"].isdigit():
            invalid.append("DATABRICKS_EXPERIMENT_ID")
        if invalid:
            raise ConfigError([], invalid)
        return cls(host=value, experiment_id=env["DATABRICKS_EXPERIMENT_ID"])


def _databricks_error(
    stage: str, response: httpx.Response, secrets: tuple[str, ...]
) -> ProviderError:
    kind, message = "http_error", ""
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        kind = _kind(data.get("error_code"), secrets, kind)
        message = _clean(data.get("message"), secrets)
    return ProviderError(stage, response.status_code, kind, message)


async def check_databricks(
    client: httpx.AsyncClient, config: DatabricksConfig, identity_token: str, stamp: str
) -> dict[str, Any]:
    """Read the experiment, then write one tag on it, as the managed identity.

    Azure Databricks accepts the Entra token as it is: there is no exchange
    step. Reading proves the sign-in; the tag proves it may write.
    """
    secrets = (identity_token,)
    headers = {"authorization": f"Bearer {identity_token}"}
    base = f"{config.host}/api/2.0/mlflow/experiments"
    start = time.perf_counter()
    try:
        read = await client.get(
            f"{base}/get", params={"experiment_id": config.experiment_id}, headers=headers
        )
        if read.status_code != 200:
            raise _databricks_error("read", read, secrets)
        read_done = time.perf_counter()
        write = await client.post(
            f"{base}/set-experiment-tag",
            json={
                "experiment_id": config.experiment_id,
                "key": "gateway.probe_last_write",
                "value": stamp,
            },
            headers=headers,
        )
        if write.status_code != 200:
            raise _databricks_error("write", write, secrets)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ProviderError("call", None, "unreachable") from exc
    try:
        experiment = read.json().get("experiment")
    except ValueError:
        experiment = None
    experiment = experiment if isinstance(experiment, dict) else {}
    return {
        "experiment_found": experiment.get("experiment_id") == config.experiment_id,
        "lifecycle_stage": _label(experiment.get("lifecycle_stage"), secrets),
        "tag_written": True,
        "read_ms": _ms(start, read_done),
        "write_ms": _ms(read_done, time.perf_counter()),
    }
