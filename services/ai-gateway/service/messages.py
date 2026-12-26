"""One model call: check what the app sent, send it on, pass the reply back.

This file is for Claude. responses.py does the same for OpenAI's models and
shares what is here.

The request is checked against a list of what the apps really send. Anything
else is refused, because an unknown option could cost money the ledger does not
know about (web search, fast mode, a second model).

Sources, read 25 December 2026: Anthropic's "Streaming messages", "Claude API
errors" and "Vision" pages, and the request type in Anthropic's Swift package
ClaudeForFoundationModels (0.2.3).
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import providers
from .prices import Tokens

FIELDS = frozenset(
    {
        "model", "messages", "max_tokens", "stream", "system", "tools", "tool_choice",
        "thinking", "temperature", "top_p", "top_k", "cache_control", "output_config",
    }
)  # fmt: skip
BLOCKS = frozenset({"text", "tool_use", "thinking", "redacted_thinking"})

# The most a picture counts for: 4,784 tokens on current Claude models. On
# OpenAI's, 3,000 at the size responses.py asks for. OpenAI's table does not
# list its newest models yet; this leaves room for them.
IMAGE_TOKENS = 5_000
# Room for what the lab adds by itself: tool instructions (up to 406 tokens)
# and the note about the reply's schema, whose size is not published.
EXTRA_TOKENS = 2_000

# The lab's own words that may be written down. Anything else becomes "other":
# the lab can add new ones, and a word we do not know could hold a user's text.
# From Anthropic's "Claude API errors" and "Stop reasons" pages, 25 December 2026.
ERROR_WORDS = frozenset(
    {
        "invalid_request_error", "authentication_error", "billing_error", "permission_error",
        "not_found_error", "conflict_error", "request_too_large", "rate_limit_error",
        "timeout_error", "api_error", "overloaded_error", "http_error",
        "enforced_spend_limit_reached", "schema_compilation_rate_limit_exceeded",
    }
)  # fmt: skip
STOP_WORDS = frozenset(
    {
        "end_turn", "max_tokens", "stop_sequence", "tool_use", "pause_turn", "refusal",
        "model_context_window_exceeded", "server_timeout",
    }
)  # fmt: skip
# Anthropic's and OpenAI's shape, or the plain UUID that Azure uses.
_REQUEST_ID = re.compile(r"req_[A-Za-z0-9]{1,60}|[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _word(value: Any, known: frozenset[str]) -> str:
    return value if isinstance(value, str) and value in known else "other"


# One event of a reply is far smaller than this.
MAX_EVENT = 4_000_000


class BadRequest(Exception):
    """The message is safe to send back: it names a field, never a value."""


@dataclass(frozen=True)
class Checked:
    body: dict[str, Any]
    logical: str
    max_tokens: int
    pictures: tuple[int, ...]  # the length of each one's base64

    def ready(self, model: str) -> tuple[bytes, int]:
        """The exact bytes to send to Claude, and the most tokens they could be."""
        return encoded({**self.body, "model": model}, self.pictures)


def encoded(body: dict[str, Any], pictures: tuple[int, ...]) -> tuple[bytes, int]:
    """The bytes of a request, and the most tokens they could be. Measured on
    what is sent, not on what arrived: writing JSON again can make it longer
    (1e15) or shorter (escaped slashes in a picture).

    A token is taken to be at least one byte of it. That is how such
    tokenizers work; the labs do not state it. A picture's data is not read as
    text, so its bytes are swapped for the most a picture costs."""
    try:
        sent = json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    except (ValueError, RecursionError):
        raise BadRequest("the body is not JSON") from None
    text = len(sent) - sum(pictures)
    return sent, text + IMAGE_TOKENS * len(pictures) + EXTRA_TOKENS


def _plain_number(text: str) -> float:
    """Refuse numbers that are short with an exponent but long without one: the
    lab may write them out in full, and then our count would be too low."""
    value = float(text)
    if value and not 1e-6 <= abs(value) < 1e15:
        raise BadRequest("the body holds a number that is too large or too small")
    return value


def _no_constant(_: str) -> Any:
    raise ValueError


def check(raw: bytes, max_output_tokens: int) -> Checked:
    try:
        body = json.loads(raw, parse_float=_plain_number, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise BadRequest("the body is not JSON") from None
    if not isinstance(body, dict):
        raise BadRequest("the body is not a JSON object")
    if set(body) - FIELDS:
        raise BadRequest("the body has a field this gateway does not accept")
    if body.get("stream") is not True:
        raise BadRequest("stream must be true")
    logical = body.get("model")
    if not isinstance(logical, str):
        raise BadRequest("model is missing")
    max_tokens = body.get("max_tokens")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int):
        raise BadRequest("max_tokens must be a whole number")
    if not 1 <= max_tokens <= max_output_tokens:
        raise BadRequest(f"max_tokens must be between 1 and {max_output_tokens}")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise BadRequest("messages is missing")

    pictures: list[int] = []
    for message in messages:
        if not isinstance(message, dict):
            raise BadRequest("messages holds something that is not a message")
        _check_content(message.get("content"), pictures)
    if not isinstance(body.get("system", ""), str):
        _check_content(body["system"], pictures)
    for tool in _list(body.get("tools"), "tools"):
        # The lab's own tools have a type of their own and can cost extra.
        if not isinstance(tool, dict) or tool.get("type", "custom") != "custom":
            raise BadRequest("tools may only hold the app's own tools")
    return Checked(body, logical, max_tokens, tuple(pictures))


def _list(value: Any, name: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise BadRequest(f"{name} must be a list")
    return value


def _check_content(content: Any, pictures: list[int], nested: bool = False) -> None:
    if isinstance(content, str):
        return
    for block in _list(content, "content"):
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "image":
            source = block.get("source")
            data = source.get("data") if isinstance(source, dict) else None
            if not isinstance(data, str) or source.get("type") != "base64":
                raise BadRequest("a picture must be sent as base64")
            pictures.append(len(data))
        elif kind == "tool_result" and not nested:
            _check_content(block.get("content"), pictures, nested=True)
        elif kind not in BLOCKS:
            raise BadRequest("content holds a kind of block this gateway does not accept")


# ------------------------------------------------------------------ the call


class Refused(Exception):
    """The lab gave no reply. `billed` is False only when that is certain."""

    def __init__(self, status: int | None, kind: str, billed: bool, retry_after: str | None = None):
        super().__init__(kind)
        self.status = status
        self.kind = kind
        self.billed = billed
        self.retry_after = retry_after


class Cut(Exception):
    """The reply stopped before its end. `kind` is a fixed word or the lab's
    error type."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass
class Reply:
    """What the gateway learns while a reply passes through. No text."""

    model: str | None = None  # as the lab wrote it: compare it, never record it
    lab_request_id: str | None = None
    stop_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    counted: bool = False  # the final count arrived
    finished: bool = False

    @property
    def tokens(self) -> Tokens:
        return Tokens.from_usage(self.usage)

    def note(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "message_start" and isinstance(event.get("message"), dict):
            message = event["message"]
            model = message.get("model")
            self.model = model if isinstance(model, str) else None
            self._count(message.get("usage"))
        elif kind == "message_delta":
            delta = event.get("delta")
            if isinstance(delta, dict):
                stop = delta.get("stop_reason")
                self.stop_reason = None if stop is None else _word(stop, STOP_WORDS)
            # Counts here are running totals, so the latest one stands.
            if isinstance(event.get("usage"), dict):
                self._count(event["usage"])
                self.counted = "output_tokens" in event["usage"]
        elif kind == "message_stop":
            self.finished = True

    def _count(self, usage: Any) -> None:
        if isinstance(usage, dict):
            self.usage.update({k: v for k, v in usage.items() if v is not None})


async def _frames(response: httpx.Response) -> AsyncIterator[bytes]:
    """Split a server-sent stream into events, byte for byte.

    httpx's own line reader is not used: it also splits at rare characters
    that may stand inside a reply's text.
    """
    held = b""
    async for piece in response.aiter_bytes():
        held = (held + piece).replace(b"\r\n", b"\n")
        while (end := held.find(b"\n\n")) >= 0:
            frame, held = held[:end], held[end + 2 :]
            if frame.strip():
                yield frame + b"\n\n"
        if len(held) > MAX_EVENT:
            raise Cut("event_too_large")
    # Whatever is left was cut off in the middle and is not passed on.


def parsed(frame: bytes) -> dict[str, Any]:
    data = b"\n".join(
        line[5:].strip() for line in frame.split(b"\n") if line.startswith(b"data:")
    )
    try:
        event = json.loads(data) if data else {}
    except (ValueError, RecursionError):
        raise Cut("event_unreadable") from None
    if not isinstance(event, dict):
        raise Cut("event_unreadable")
    return event


def _error_kind(value: Any) -> tuple[str, str | None]:
    """(error type, error code) from an Anthropic error body or event."""
    error = value.get("error") if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return "http_error", None
    details = error.get("details")
    code = details.get("error_code") if isinstance(details, dict) else None
    return _word(error.get("type"), ERROR_WORDS), code and _word(code, ERROR_WORDS)


def claude(
    client: httpx.AsyncClient, config: providers.AnthropicConfig, token: str, body: bytes
) -> Call:
    return Call(
        client,
        client.build_request(
            "POST",
            f"{config.base_url}/v1/messages",
            headers={
                "authorization": f"Bearer {token}",
                "anthropic-version": config.version,
                "accept": "text/event-stream",
                "content-type": "application/json",
            },
            content=body,
        ),
    )


class Call:
    """One call to a lab. `start` sends it and waits for the first event, so
    a refusal can still be answered with a proper status. `frames` then gives
    the reply, event by event: Claude's exactly as the lab sent it."""

    id_header = "request-id"

    def __init__(self, client: httpx.AsyncClient, request: httpx.Request) -> None:
        self.reply = Reply()
        self._client = client
        self._request = request
        self._response: httpx.Response | None = None
        self._source: AsyncIterator[bytes] | None = None
        self._first: list[tuple[str, bytes]] = []

    def _translate(self, frame: bytes) -> Iterator[tuple[dict[str, Any], bytes]]:
        """What one event of the lab becomes: Claude's event, and its bytes for
        the phone. Raises Cut when the lab reports an error."""
        event = parsed(frame)
        if event.get("type") == "error":
            raise Cut(_error_kind(event)[0])
        yield event, frame

    def _refused(self, status: int, value: Any, retry_after: str | None) -> Refused:
        """From the body of an answer that is not a reply."""
        kind, code = _error_kind(value)
        # A refused request makes no tokens. After a 5xx other than "busy",
        # work may have been done, so the reservation is kept.
        billed = status >= 500 and status != 529
        return Refused(status, code if code and code != "other" else kind, billed, retry_after)

    async def start(self) -> None:
        try:
            self._response = await self._client.send(self._request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise Refused(None, "unreachable", billed=False) from None
        except httpx.HTTPError:
            # It may have arrived, so it may be billed. It is not sent again.
            raise Refused(None, "no_answer", billed=True) from None
        response = self._response
        lab_id = response.headers.get(self.id_header, "")
        self.reply.lab_request_id = lab_id if _REQUEST_ID.fullmatch(lab_id) else None
        if response.status_code != 200:
            raise await self._refusal(response)
        if not response.headers.get("content-type", "").startswith("text/event-stream"):
            raise Refused(200, "not_a_stream", billed=True)
        self._source = _frames(response)
        try:
            async for frame in self._source:
                for event, sent in self._translate(frame):
                    self.reply.note(event)
                    self._first.append((str(event.get("type")), sent))
                if any(kind == "message_start" for kind, _ in self._first):
                    return
        except httpx.HTTPError:
            raise Refused(200, "no_answer", billed=True) from None
        except Cut as exc:
            raise Refused(200, exc.kind, billed=True) from None
        raise Refused(200, "empty_reply", billed=True)

    async def _refusal(self, response: httpx.Response) -> Refused:
        body = b""
        try:
            async for piece in response.aiter_bytes():
                body += piece
                if len(body) > 65_536:
                    break
            value = json.loads(body)
        except (httpx.HTTPError, ValueError, RecursionError):
            value = None
        return self._refused(response.status_code, value, response.headers.get("retry-after"))

    async def frames(self) -> AsyncGenerator[tuple[str, bytes]]:
        """(event type, its bytes). Raises Cut unless message_stop arrives."""
        assert self._source is not None
        for item in self._first:
            yield item
        try:
            async for frame in self._source:
                for event, sent in self._translate(frame):
                    self.reply.note(event)
                    yield str(event.get("type")), sent
                if self.reply.finished:
                    return
        except httpx.HTTPError:
            raise Cut("connection_lost") from None
        raise Cut("ended_early")

    async def close(self) -> None:
        if self._response is not None:
            await self._response.aclose()
