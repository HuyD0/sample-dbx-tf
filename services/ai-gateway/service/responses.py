"""One call to an OpenAI model, at OpenAI or in Microsoft Foundry.

The apps speak Claude's Messages format whoever answers. This file writes the
checked request again in the Responses format, and turns the reply's events
into Claude's while they arrive, so the rest of the gateway and the apps see
no difference.

What does not carry over:
- temperature, top_p and top_k are left out. Reasoning models refuse them.
- Claude's thinking in an earlier turn is left out. So is the model's own: it
  is not asked for, so a model that has used a tool starts its thinking again.
- cache_control is left out. These models cache a long prompt by themselves.

Sources, read 26 December 2026. OpenAI: the reference of "Create a response"
and "Streaming events", and the guides "Function calling", "Structured
outputs", "Reasoning", "Prompt caching", "Images and vision" and "Error codes".
Microsoft Learn: the Azure OpenAI Responses API pages.

Not confirmed: that Foundry sends every event in the same order as OpenAI. The
blocks are kept apart by the reply's own numbers, so the order does not matter.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx

from . import messages, providers
from .messages import BadRequest, Checked, Cut

IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# The labs' words for what went wrong, in the words the gateway already knows.
# A word that is not here is never written down.
ERRORS = {
    "invalid_request_error": "invalid_request_error",
    "invalid_prompt": "invalid_request_error",
    "context_length_exceeded": "invalid_request_error",
    "content_filter": "invalid_request_error",
    "user_error": "invalid_request_error",
    "authentication_error": "authentication_error",
    "invalid_api_key": "authentication_error",
    "permission_error": "permission_error",
    "forbidden": "permission_error",
    "model_not_found": "not_found_error",
    "DeploymentNotFound": "not_found_error",
    "rate_limit_error": "rate_limit_error",
    "rate_limit_exceeded": "rate_limit_error",
    "too_many_requests": "rate_limit_error",
    "slow_down": "rate_limit_error",
    "server_is_overloaded": "overloaded_error",
    "server_error": "api_error",
    # Used up until someone pays or raises a limit. Trying again does not help.
    "insufficient_quota": "billing_error",
    "credit_balance_exhausted": "billing_error",
    "organization_spend_limit_exceeded": "enforced_spend_limit_reached",
    "project_spend_limit_exceeded": "enforced_spend_limit_reached",
    "api_key_spend_limit_exceeded": "enforced_spend_limit_reached",
    "organization_usage_limit_exceeded": "enforced_spend_limit_reached",
}
BY_STATUS = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
}


# --------------------------------------------------------------- the request


def ready(checked: Checked, model: str) -> tuple[bytes, int]:
    """The exact bytes to send, and the most tokens they could be."""
    provider, name = providers.split_model(model)
    if checked.max_tokens < providers.MIN_OUTPUT_TOKENS:
        raise BadRequest(f"max_tokens must be at least {providers.MIN_OUTPUT_TOKENS}")
    body = checked.body
    asked: list[dict[str, Any]] = []
    if system := _texts(body.get("system")):
        # Not `instructions`: newer models never cache those.
        asked.append({"role": "developer", "content": "\n\n".join(system)})
    for message in body["messages"]:
        asked += _items(message)
    request: dict[str, Any] = {
        "model": name,
        "input": asked,
        "max_output_tokens": checked.max_tokens,
        "stream": True,
        "store": False,
    }
    if provider == "openai":
        # Left out, the project's own setting decides, and faster ones cost more.
        request["service_tier"] = "default"
    if tools := body.get("tools"):
        request["tools"] = [_tool(tool) for tool in tools]
        if (choice := _tool_choice(body.get("tool_choice"))) is not None:
            request["tool_choice"] = choice
    options = _object(body.get("output_config"), "output_config")
    if effort := _effort(options.get("effort"), body.get("thinking"), name):
        request["reasoning"] = {"effort": effort}
    if (wanted := options.get("format")) is not None:
        request["text"] = {"format": _format(_object(wanted, "output_config"))}
    return messages.encoded(request, _pictures(asked))


def _pictures(items: list[dict[str, Any]]) -> tuple[int, ...]:
    """The length of each picture's data. Read from what is sent: a picture
    that was counted but not sent would make the call look cheaper than it is."""
    return tuple(
        len(part["image_url"].partition(",")[2])
        for item in items
        for parts in (item.get("content"), item.get("output"))
        if isinstance(parts, list)
        for part in parts
        if part["type"] == "input_image"
    )


def _object(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise BadRequest(f"{name} must be an object")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise BadRequest(f"{name} must be text")
    return value


def _blocks(content: Any) -> list[dict[str, Any]]:
    """The kinds of block were checked when the request came in (messages.py)."""
    return [{"type": "text", "text": content}] if isinstance(content, str) else content or []


def _texts(content: Any) -> list[str]:
    blocks = _blocks(content)
    if any(block["type"] != "text" for block in blocks):
        raise BadRequest("system may only hold text")
    return [text for block in blocks if (text := _string(block.get("text"), "text"))]


def _part(block: dict[str, Any]) -> dict[str, Any]:
    if block["type"] == "text":
        return {"type": "input_text", "text": _string(block.get("text"), "text")}
    if block["type"] != "image":
        raise BadRequest("a message holds a kind of block that does not belong there")
    kind = block["source"].get("media_type")
    if not isinstance(kind, str) or kind not in IMAGE_TYPES:
        raise BadRequest("a picture must be a JPEG, PNG, GIF or WebP")
    # "high" has a limit on every model whose sizes are published: 3,000
    # tokens. "auto" can be ten times that.
    data = f"data:{kind};base64,{block['source']['data']}"
    return {"type": "input_image", "image_url": data, "detail": "high"}


def _items(message: dict[str, Any]) -> list[dict[str, Any]]:
    role, blocks = message.get("role"), _blocks(message.get("content"))
    items: list[dict[str, Any]] = []
    if role == "assistant":
        for block in blocks:
            if block["type"] == "text":
                items.append({"role": "assistant", "content": _string(block.get("text"), "text")})
            elif block["type"] == "tool_use":
                items.append(
                    {
                        "type": "function_call",
                        "call_id": _string(block.get("id"), "id"),
                        "name": _string(block.get("name"), "name"),
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                    }
                )
            elif block["type"] not in ("thinking", "redacted_thinking"):
                raise BadRequest("a message holds a kind of block that does not belong there")
        return items
    if role != "user":
        raise BadRequest("a message's role must be user or assistant")
    parts: list[dict[str, Any]] = []
    for block in blocks:
        if block["type"] != "tool_result":
            parts.append(_part(block))
            continue
        if parts:
            items.append({"role": "user", "content": parts})
            parts = []
        result = [_part(inner) for inner in _blocks(block.get("content"))]
        if block.get("is_error"):
            result.insert(0, {"type": "input_text", "text": "The tool failed."})
        call_id = _string(block.get("tool_use_id"), "tool_use_id")
        items.append(
            {"type": "function_call_output", "call_id": call_id, "output": result or ""}
        )
    if parts:
        items.append({"role": "user", "content": parts})
    return items


def _tool(tool: dict[str, Any]) -> dict[str, Any]:
    made = {
        "type": "function",
        "name": _string(tool.get("name"), "name"),
        "parameters": _object(tool.get("input_schema"), "input_schema"),
        # As with Claude: the model follows the schema, without a guarantee.
        "strict": False,
    }
    if tool.get("description") is not None:
        made["description"] = _string(tool["description"], "description")
    return made


def _tool_choice(value: Any) -> Any:
    choice = _object(value, "tool_choice")
    if not choice:
        return None
    if choice.get("type") == "tool":
        return {"type": "function", "name": _string(choice.get("name"), "name")}
    for theirs, ours in (("auto", "auto"), ("any", "required"), ("none", "none")):
        if choice.get("type") == theirs:
            return ours
    raise BadRequest("tool_choice is not one this gateway accepts")


def _effort(asked: Any, thinking: Any, name: str) -> str | None:
    if asked is None:
        # Some models refuse "none", so "low" is the least that always works.
        return "low" if _object(thinking, "thinking").get("type") == "disabled" else None
    if asked not in EFFORTS:
        raise BadRequest("effort is not one this gateway accepts")
    # These stop one step earlier.
    return "xhigh" if asked == "max" and name.startswith("gpt-5.4") else asked


def _format(wanted: dict[str, Any]) -> dict[str, Any]:
    if wanted.get("type") != "json_schema":
        raise BadRequest("output_config.format must be json_schema")
    schema = _object(wanted.get("schema"), "schema")
    made = {"type": "json_schema", "name": "reply"}
    try:
        return {**made, "strict": True, "schema": _strict(schema, root=True)}
    except _NotStrict:
        # Still asked for, but the lab does not promise to keep to it.
        return {**made, "strict": False, "schema": schema}


# What the strict rules are documented to allow. One word outside this and the
# lab refuses the whole request, so then the form is sent without strict.
STRICT_WORDS = frozenset(
    {
        "type", "properties", "required", "additionalProperties", "items", "enum", "const",
        "anyOf", "$ref", "$defs", "title", "description", "format", "pattern", "minLength",
        "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
        "multipleOf", "minItems", "maxItems",
    }
)  # fmt: skip
STRICT_TYPES = ("string", "number", "boolean", "integer", "object", "array", "null")
STRICT_FORMATS = (
    "date-time", "time", "date", "duration", "email", "hostname", "ipv4", "ipv6", "uuid",
)  # fmt: skip


class _NotStrict(Exception):
    pass


def _strict(schema: Any, root: bool = False) -> dict[str, Any]:
    """The same schema by OpenAI's stricter rules: every property is required,
    and one that may be left out may be null instead."""
    if not isinstance(schema, dict) or set(schema) - STRICT_WORDS:
        raise _NotStrict
    if root and (schema.get("type") != "object" or "$ref" in schema):
        raise _NotStrict
    if "$ref" in schema:
        # Nothing may stand beside a reference.
        return {"$ref": schema["$ref"]}
    if not {"type", "enum", "const", "anyOf"} & set(schema):
        raise _NotStrict
    # One type, or a list of them: ["object", "null"] is an object that may be null.
    kinds = schema.get("type", [])
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if any(kind not in STRICT_TYPES for kind in kinds):
        raise _NotStrict
    if ("array" in kinds) != ("items" in schema) or ("properties" in schema and "object" not in kinds):
        raise _NotStrict
    if "format" in schema and schema["format"] not in STRICT_FORMATS:
        raise _NotStrict
    made = dict(schema)
    if "$defs" in schema:
        if not isinstance(schema["$defs"], dict):
            raise _NotStrict
        made["$defs"] = {key: _strict(value) for key, value in schema["$defs"].items()}
    if "items" in schema:
        made["items"] = _strict(schema["items"])
    if "anyOf" in schema:
        if not isinstance(schema["anyOf"], list):
            raise _NotStrict
        made["anyOf"] = [_strict(value) for value in schema["anyOf"]]
    if "object" in kinds:
        fields, needed = schema.get("properties", {}), schema.get("required", [])
        if not isinstance(fields, dict) or not isinstance(needed, list):
            raise _NotStrict
        if schema.get("additionalProperties", False) is not False:
            raise _NotStrict
        made["properties"] = {
            key: _strict(value) if key in needed else {"anyOf": [_strict(value), {"type": "null"}]}
            for key, value in fields.items()
        }
        made["required"] = list(fields)
        made["additionalProperties"] = False
    return made


# ----------------------------------------------------------------- the reply


class Call(messages.Call):
    """Like messages.Call, for a lab that answers in the Responses format."""

    id_header = "x-request-id"

    def __init__(
        self,
        client: httpx.AsyncClient,
        config: providers.OpenAIConfig | providers.FoundryConfig,
        token: str,
        body: bytes,
        provider: str,
    ) -> None:
        request = client.build_request(
            "POST",
            f"{config.base_url}/responses",
            headers={
                "authorization": f"Bearer {token}",
                "accept": "text/event-stream",
                "content-type": "application/json",
            },
            content=body,
            # Nothing is sent while the model thinks, so a long silence is
            # normal. The gateway's own limit for the whole call still holds.
            timeout=httpx.Timeout(240.0, connect=10.0),
        )
        super().__init__(client, request)
        self._provider = provider
        self._open: dict[tuple[Any, ...], int] = {}
        self._blocks = 0
        self._filled: set[tuple[Any, ...]] = set()
        self._tools = False
        self._declined = False

    def _error(self, value: Any, status: int | None = None) -> str:
        value = value if isinstance(value, dict) else {}
        inner = value.get("error")
        error = inner if isinstance(inner, dict) else value
        for name in ("code", "type"):
            word = error.get(name)
            if isinstance(word, str) and word in ERRORS:
                return ERRORS[word]
        return BY_STATUS.get(status or 0, "http_error")

    def _refused(self, status: int, value: Any, retry_after: str | None) -> messages.Refused:
        kind = self._error(value, status)
        # Too busy to begin, so nothing was made. Any other 5xx may be billed.
        busy = status == 503 and kind == "overloaded_error"
        return messages.Refused(529 if busy else status, kind, status >= 500 and not busy, retry_after)

    def _translate(self, frame: bytes) -> Iterator[tuple[dict[str, Any], bytes]]:
        event = messages.parsed(frame)
        kind = event.get("type")
        if kind == "error":
            raise Cut(self._error(event))
        if kind == "response.created":
            yield _sent(self._begin(event.get("response")))
        elif kind in ("response.output_text.delta", "response.refusal.delta"):
            self._declined |= kind == "response.refusal.delta"
            key = ("text", event.get("output_index"), event.get("content_index"))
            if key not in self._open:
                yield self._start(key, {"type": "text", "text": ""})
            yield self._delta(key, {"type": "text_delta", "text": _text(event.get("delta"))})
        elif kind in ("response.output_text.done", "response.refusal.done"):
            yield from self._stop(("text", event.get("output_index"), event.get("content_index")))
        elif kind == "response.output_item.added":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "function_call":
                self._tools = True
                yield self._start(
                    ("tool", event.get("output_index")),
                    {
                        "type": "tool_use",
                        "id": _text(item.get("call_id")),
                        "name": _text(item.get("name")),
                        "input": {},
                    },
                )
        elif kind == "response.function_call_arguments.delta":
            key = ("tool", event.get("output_index"))
            if key in self._open:
                self._filled.add(key)
                yield self._delta(key, _arguments(event.get("delta")))
        elif kind == "response.function_call_arguments.done":
            key = ("tool", event.get("output_index"))
            if key in self._open and key not in self._filled:
                yield self._delta(key, _arguments(event.get("arguments")))
            yield from self._stop(key)
        elif kind in ("response.completed", "response.incomplete"):
            yield from self._end(event.get("response"), kind == "response.completed")
        elif kind == "response.failed":
            raise Cut(self._error(event.get("response")))

    def _begin(self, response: Any) -> dict[str, Any]:
        response = response if isinstance(response, dict) else {}
        return {
            "type": "message_start",
            "message": {
                "id": _text(response.get("id")),
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": f"{self._provider}/{_text(response.get('model'))}",
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        }

    def _start(self, key: tuple[Any, ...], block: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        index = self._open[key] = self._blocks
        self._blocks += 1
        return _sent({"type": "content_block_start", "index": index, "content_block": block})

    def _delta(self, key: tuple[Any, ...], delta: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        return _sent({"type": "content_block_delta", "index": self._open[key], "delta": delta})

    def _stop(self, key: tuple[Any, ...]) -> Iterator[tuple[dict[str, Any], bytes]]:
        if key in self._open:
            yield _sent({"type": "content_block_stop", "index": self._open.pop(key)})

    def _end(self, response: Any, whole: bool) -> Iterator[tuple[dict[str, Any], bytes]]:
        response = response if isinstance(response, dict) else {}
        if whole:
            reason = "refusal" if self._declined else "tool_use" if self._tools else "end_turn"
        else:
            details = response.get("incomplete_details")
            why = details.get("reason") if isinstance(details, dict) else None
            if why not in ("max_output_tokens", "content_filter"):
                raise Cut("ended_early")
            reason = "max_tokens" if why == "max_output_tokens" else "refusal"
        for key in list(self._open):
            yield from self._stop(key)
        usage = _usage(response.get("usage"))
        end = {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None}}
        # The app needs a number. The gateway must know when there was none.
        yield {**end, "usage": usage}, _sent({**end, "usage": usage or {"output_tokens": 0}})[1]
        yield _sent({"type": "message_stop"})


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _arguments(value: Any) -> dict[str, Any]:
    return {"type": "input_json_delta", "partial_json": _text(value)}


def _sent(event: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    # A lone half of a character pair cannot be written as UTF-8.
    return event, f"event: {event['type']}\ndata: {data}\n\n".encode(errors="replace")


def _usage(value: Any) -> dict[str, int]:
    """OpenAI's counts in Claude's words. Empty when the final count is missing.

    OpenAI's input count holds the cached and the written tokens too. Claude's
    does not. Thinking is part of the output count at both."""

    def number(source: Any, name: str) -> int | None:
        found = source.get(name) if isinstance(source, dict) else None
        ok = isinstance(found, int) and not isinstance(found, bool) and found >= 0
        return found if ok else None

    prompt, output = number(value, "input_tokens"), number(value, "output_tokens")
    if prompt is None or output is None:
        return {}
    details = value.get("input_tokens_details")
    read = min(number(details, "cached_tokens") or 0, prompt)
    written = min(number(details, "cache_write_tokens") or 0, prompt - read)
    return {
        "input_tokens": prompt - read - written,
        "cache_creation_input_tokens": written,
        "cache_read_input_tokens": read,
        "output_tokens": output,
    }
