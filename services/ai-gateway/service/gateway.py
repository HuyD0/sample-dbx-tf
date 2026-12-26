"""The gateway's paths, and the order things happen in for one model call.

    POST /attest/challenge   a one-time challenge
    POST /attest/register    a new install proves itself, once
    POST /session            a signature in, a 15-minute token out
    POST /ai-gateway/anthropic/v1/messages   a model call
    GET  /status             this install's spending and limits

Every error is in Anthropic's envelope, because the apps call through
Anthropic's Swift package. Where the app has to tell cases apart, the message
starts with a fixed word (MARK_*). The apps are built against these words.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.requests import ClientDisconnect

from . import attest, identity, messages, prices, providers, responses, signin
from .ledger import CapReached, Ledger, Reservation, Unsure
from .settings import Settings
from .storage import Store, StoreError, TableStore
from .tokens import Tokens
from .traces import MlflowTraces, Traces, only_listed

MARK_CAP = "gateway_cap_reached"
MARK_REVOKED = "gateway_revoked"
MARK_UNKNOWN_KEY = "gateway_unknown_key"
MARK_CUT = "gateway_stream_cut"
MARK_UNAVAILABLE = "gateway_unavailable"

FEATURES = frozenset({"planner", "ask", "capture", "reminder", "explain", "sprint", "test"})

# Azure ends a request at 240 seconds. Stopping first lets us say so properly.
CALL_SECONDS = 225
BODY_SECONDS = 30
# Azure stops a container 30 seconds after asking it to. Answers that are still
# running by then are ended a little earlier, with the event that says so.
STOP_SECONDS = 15
# A little longer for a phone that has stopped reading. Then its answer is dropped.
SEND_SECONDS = 3
# When the records cannot be updated, wait and try again.
SETTLE_AGAIN = (1.0, 5.0, 20.0)
SIGN_IN_BYTES = 65_536

# "ClaudeForFoundationModels/0.2.3 (<bundle ID>/<app version>; Swift/6.3; iOS/27.0)"
_APP_VERSION = re.compile(r"\((?!Swift/)[^/;()\s]+/([0-9]+(?:\.[0-9]+){0,3});")

# What a lab may add to the name of the model we asked for.
_DATE = r"(-\d{8}|-\d{4}-\d{2}-\d{2})?"

log = logging.getLogger("gateway")
if not log.handlers:
    # uvicorn sets up its own loggers only.
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)


def _log(event: str, **fields: Any) -> None:
    log.info(json.dumps({"event": event, **fields}, separators=(",", ":")))


class Problem(Exception):
    """An answer other than a good one. `reason` is a fixed word for the log. It is left out
    where the failure already has a log line of its own. The phone never sees it."""

    def __init__(
        self,
        status: int,
        kind: str,
        message: str,
        headers: dict[str, str] | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status, self.kind, self.message = status, kind, message
        self.headers = headers or {}
        self.reason = reason


def _unavailable(message: str, status: int = 503) -> Problem:
    return Problem(status, "api_error", f"{MARK_UNAVAILABLE}: {message}")


def _envelope(kind: str, message: str, request_id: str) -> dict[str, Any]:
    return {
        "type": "error",
        "error": {"type": kind, "message": message},
        "request_id": request_id,
    }


class Gateway:
    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        store: Store | None = None,
        traces: Traces | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        call_seconds: float = CALL_SECONDS,
    ) -> None:
        self.settings = settings
        self.client = client
        self.tokens = Tokens(client)
        self.store = store or TableStore.for_account(
            settings.storage_account, settings.table, self.tokens.storage
        )
        self.traces = traces or MlflowTraces(self.tokens)
        self.ledger = Ledger(self.store, settings, now)
        self.signin = signin.SignIn(self.store, settings, now)
        # Signing in takes three requests, and each app does it every 14 minutes.
        # The totals are high, so that a few strangers cannot use them up and
        # lock everyone out. Calls with a good token are counted apart.
        self.sign_in_limit = signin.RateLimit(30, 3000, now)
        self.call_limit = signin.RateLimit(60, 20_000, now)
        self.install_limit = signin.RateLimit(60, 600, now)
        # Anyone can be refused, so refusals must not fill the log: this many
        # lines a minute for one reason, and for all of them.
        self.refusal_lines = signin.RateLimit(10, 60, now)
        self.call_seconds = call_seconds
        self._tasks: set[asyncio.Task[Any]] = set()
        self._stop_at = float("inf")
        self._limits: dict[asyncio.Timeout, float] = {}

    def spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Run something that must finish even if the phone goes away."""
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def warm(self) -> None:
        """Fetch the slow tokens as soon as the service wakes. The first Azure
        token takes about three seconds. A failure here is met again, and
        answered properly, by the first real call."""

        async def quiet(work: Coroutine[Any, Any, Any]) -> None:
            try:
                await work
            except Exception as exc:  # noqa: BLE001
                _log("warm_failed", error=type(exc).__name__)

        await asyncio.gather(
            quiet(self.tokens.storage()),
            *(quiet(getattr(self.tokens, lab)()) for lab in sorted(self.settings.labs)),
        )

    def stop(self) -> None:
        """The platform is about to stop this container."""
        self._stop_at = asyncio.get_running_loop().time() + STOP_SECONDS
        for limit, extra in self._limits.items():
            when = limit.when()
            if not limit.expired() and (when is None or when > self._stop_at + extra):
                limit.reschedule(self._stop_at + extra)

    @asynccontextmanager
    async def _until(self, deadline: float, extra: float = 0) -> AsyncIterator[None]:
        """A time limit that moves closer when the container is stopping."""
        when = min(deadline, self._stop_at + extra)
        async with asyncio.timeout_at(None if when == float("inf") else when) as limit:
            self._limits[limit] = extra
            try:
                yield
            finally:
                self._limits.pop(limit, None)

    async def close(self) -> None:
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=20)
        await self.store.close()
        await self.client.aclose()

    # ------------------------------------------------------------ one call

    async def caller(self, request: Request) -> signin.Caller:
        """Who is calling, once the request limits and the token are in order."""
        if not self.call_limit.allow(_address(request)):
            raise _too_many("address")
        try:
            caller = await self.signin.caller(request.headers.get("authorization", ""))
        except signin.NotSignedIn as exc:
            raise Problem(
                401, "authentication_error", "the session is missing or over", reason=exc.reason
            ) from None
        request.state.app_name = caller.app.name
        if not self.install_limit.allow(caller.install):
            raise _too_many("install")
        return caller

    def refused(self, request: Request, step: str, problem: Problem, request_id: str) -> None:
        """One line for a request that was turned away before it became a call."""
        if problem.reason is None or not self.refusal_lines.allow(problem.reason):
            return
        line = {
            "request_id": request_id,
            "step": step,
            "reason": problem.reason,
            "status": problem.status,
            "app": getattr(request.state, "app_name", None),
            "app_version": _app_version(request.headers.get("user-agent", "")),
        }
        _log("refused", **{name: value for name, value in line.items() if value is not None})

    async def model_call(self, request: Request, request_id: str) -> Response:
        began, began_ns = time.perf_counter(), time.time_ns()
        deadline = asyncio.get_running_loop().time() + self.call_seconds
        caller = await self.caller(request)
        raw = await _body(request, self.settings.max_body_bytes)
        try:
            checked = messages.check(raw, self.settings.max_output_tokens)
            if checked.logical not in caller.app.models:
                raise Problem(
                    404,
                    "not_found_error",
                    "this app has no model of that name",
                    reason="model_not_allowed",
                )
            model = self.settings.models[checked.logical]
            lab, _ = providers.split_model(model)
            ready = checked.ready(model) if lab == "anthropic" else responses.ready(checked, model)
            body, prompt_tokens = ready
        except messages.BadRequest as exc:
            # Our own fixed words, never the caller's (messages.py).
            raise Problem(400, "invalid_request_error", str(exc), reason=str(exc)) from None
        amount = prices.worst_case(model, prompt_tokens, checked.max_tokens)

        feature = request.headers.get("x-gateway-feature", "")
        record: dict[str, Any] = {
            "request_id": request_id,
            "app": caller.app.name,
            "install": caller.install[:12],
            "feature": feature if feature in FEATURES else "unknown",
            "logical_model": checked.logical,
            "provider": lab,
            "model": model,
            "reserved_micros": amount,
            "app_version": _app_version(request.headers.get("user-agent", "")),
        }

        try:
            held = await self.ledger.reserve(
                request_id, caller.app, caller.install, lab, amount
            )
        except CapReached as exc:
            _log("cap_reached", which=exc.which, **record)
            raise Problem(
                429, "rate_limit_error", f"{MARK_CAP}: the spending limit is used up"
            ) from None
        except Unsure as exc:
            # The lab is not called, so whatever was written is given back.
            self.spawn(self._settle(exc.reservation, 0))
            raise

        call: messages.Call | None = None
        try:
            async with self._until(deadline):
                call = await self._call(lab, body)
                await call.start()
        except BaseException as exc:
            # Nothing was billed when we never got as far as calling, or when
            # the lab plainly refused. Otherwise the reservation stays.
            free = not exc.billed if isinstance(exc, messages.Refused) else call is None
            if free:
                await asyncio.shield(self.spawn(self._settle(held, 0)))
            if call is not None:
                await call.close()
            if not isinstance(exc, Exception):
                raise  # the request was cancelled
            problem = self._refusal(exc, lab)
            record |= {
                "outcome": _reason(exc),
                "status": problem.status,
                "cost_micros": 0 if free else amount,
                "total_ms": _since(began),
            }
            if call is not None:
                record["lab_request_id"] = call.reply.lab_request_id
            _log("call", **only_listed(record))
            self.spawn(self._trace(caller.app.experiment, record, began_ns))
            raise problem from None

        record["first_event_ms"] = _since(began)
        # What stands if the phone goes away in the middle.
        record |= {"outcome": "phone_left", "status": 200, "cost_micros": amount}
        frames = self._relay(call, held, model, record, deadline, request_id)

        async def after() -> None:
            await frames.aclose()
            await call.close()
            if record["cost_micros"] == amount:
                await self._correct(call.reply, held, model, record)
            record.update(_facts(call.reply, model), total_ms=_since(began))
            _log("call", **only_listed(record))
            await self._trace(caller.app.experiment, record, began_ns)

        return _Reply(
            frames,
            lambda: self.spawn(after()),
            lambda: self._until(float("inf"), SEND_SECONDS),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Request-Id": request_id},
        )

    async def _call(self, lab: str, body: bytes) -> messages.Call:
        """Sign in at the lab and get the call ready. Nothing is sent to a model yet."""
        if lab == "anthropic":
            claude, token = await self.tokens.anthropic()
            return messages.claude(self.client, claude, token, body)
        config, token = await (
            self.tokens.openai() if lab == "openai" else self.tokens.foundry()
        )
        return responses.Call(self.client, config, token, body, lab)

    async def _relay(
        self,
        call: messages.Call,
        held: Reservation,
        model: str,
        record: dict[str, Any],
        deadline: float,
        request_id: str,
    ) -> AsyncGenerator[bytes]:
        events = call.frames()
        try:
            while True:
                # The limit covers waiting for the lab, not sending to the
                # phone, so there is always a chance to say what happened.
                async with self._until(deadline):
                    item = await anext(events, None)
                if item is None:
                    return
                kind, frame = item
                if kind == "message_stop":
                    # Settled before the last event goes out: the phone may
                    # hang up the moment it has it.
                    record["outcome"] = "no_count"
                    if call.reply.counted:
                        record["outcome"] = "ok"
                        cost = prices.cost(model, call.reply.tokens)
                        if await asyncio.shield(self.spawn(self._settle(held, cost))):
                            record["cost_micros"] = cost
                yield frame
        except (messages.Cut, TimeoutError) as exc:
            # Never just end: the app would take a short answer for a whole one.
            stopping = asyncio.get_running_loop().time() >= self._stop_at
            limit = "stopping" if stopping else "time_limit"
            record["outcome"] = exc.kind if isinstance(exc, messages.Cut) else limit
            error = _envelope("api_error", f"{MARK_CUT}: the answer stopped early", request_id)
            yield b"event: error\ndata: " + json.dumps(error).encode() + b"\n\n"
        except Exception as exc:  # noqa: BLE001 - the server would log its message
            _log("internal_error", request_id=request_id, error=type(exc).__name__)
            record["outcome"] = "internal_error"
            error = _envelope("api_error", f"{MARK_CUT}: the answer stopped early", request_id)
            yield b"event: error\ndata: " + json.dumps(error).encode() + b"\n\n"

    async def _correct(
        self, reply: messages.Reply, held: Reservation, model: str, record: dict[str, Any]
    ) -> None:
        """For a reply that did not end normally: use the final count if it came.
        Without one the full amount stands, unless more is already known to be spent."""
        cost = prices.cost(model, reply.tokens)
        final = reply.counted and reply.stop_reason is not None
        if (final or cost > held.amount) and await self._settle(held, cost):
            record["cost_micros"] = cost

    async def _settle(self, held: Reservation, cost: int) -> bool:
        """True when done at once. Otherwise it is tried again in the background."""
        if await self._settled(held, cost):
            return True

        async def later() -> None:
            for seconds in SETTLE_AGAIN:
                await asyncio.sleep(seconds)
                if await self._settled(held, cost):
                    return
            # The full amount stays, which is the safe side.
            _log("unsettled", request_id=held.id)

        self.spawn(later())
        return False

    async def _settled(self, held: Reservation, cost: int) -> bool:
        try:
            await self.ledger.settle(held, cost)
            return True
        except Exception as exc:  # noqa: BLE001 - the reply is already paid for
            _log("settle_failed", request_id=held.id, error=type(exc).__name__)
            return False

    async def _trace(self, experiment: str | None, record: dict[str, Any], began_ns: int) -> None:
        if experiment is None:
            return
        try:
            async with asyncio.timeout(60):
                await self.traces.write(experiment, only_listed(record), began_ns, time.time_ns())
        except Exception as exc:  # noqa: BLE001 - a trace never matters to a call
            _log("trace_failed", request_id=record["request_id"], error=type(exc).__name__)

    def _refusal(self, exc: Exception, lab: str) -> Problem:
        if isinstance(exc, TimeoutError):
            return _unavailable("the model did not answer in time", 504)
        if not isinstance(exc, messages.Refused):
            return _unavailable("the gateway could not sign in to the model provider")
        if exc.status == 401:
            self.tokens.forget(lab)
        busy = exc.status in (429, 529) or exc.kind in ("overloaded_error", "rate_limit_error")
        if exc.kind in ("enforced_spend_limit_reached", "billing_error"):
            busy = False
        if busy:
            retry = exc.retry_after or ""
            headers = {"Retry-After": retry} if retry.isascii() and retry.isdigit() else {}
            if exc.status == 429 or exc.kind == "rate_limit_error":
                return Problem(429, "rate_limit_error", "the model provider is busy", headers)
            return Problem(529, "overloaded_error", "the model provider is busy", headers)
        if exc.status in (400, 413) and exc.kind in ("invalid_request_error", "request_too_large"):
            # This is also how the lab says that its own monthly limit is used
            # up. The two cannot be told apart without reading its message.
            return Problem(400, "invalid_request_error", "the model provider refused the request")
        return _unavailable("the model provider did not answer", 502)


class _Reply(StreamingResponse):
    """A streamed reply that always runs `after`: once the reply is sent and
    closed, as soon as the phone hangs up, or when the container has to stop."""

    def __init__(
        self,
        content: AsyncGenerator[bytes],
        after: Callable[[], asyncio.Task[None]],
        limit: Callable[[], AbstractAsyncContextManager[None]],
        **options: Any,
    ) -> None:
        super().__init__(content, **options)
        self._after = after
        self._limit = limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            async with self._limit():
                await super().__call__(scope, receive, send)
        except (ClientDisconnect, TimeoutError):
            pass
        finally:
            # Waited for, so that the platform sees the request as still running.
            await asyncio.shield(self._after())


def _facts(reply: messages.Reply, model: str) -> dict[str, Any]:
    tokens = reply.tokens
    return {
        "lab_request_id": reply.lab_request_id,
        # The lab may add a date to the name we asked for.
        "model": model if re.fullmatch(re.escape(model) + _DATE, reply.model or model) else "other",
        "stop_reason": reply.stop_reason,
        "input_tokens": tokens.prompt,
        "cache_read_tokens": tokens.cache_read,
        "cache_write_tokens": tokens.cache_write_5m + tokens.cache_write_1h,
        "output_tokens": tokens.output,
    }


def _reason(exc: Exception) -> str:
    if isinstance(exc, messages.Refused):
        return exc.kind
    if isinstance(exc, TimeoutError):
        return "time_limit"
    if isinstance(exc, identity.IdentityError):
        return exc.reason
    if isinstance(exc, providers.ProviderError):
        return f"{exc.stage}_{exc.kind}"
    return type(exc).__name__


def _since(began: float) -> int:
    return round((time.perf_counter() - began) * 1000)


def _too_many(who: str) -> Problem:
    return Problem(
        429, "rate_limit_error", "too many requests", {"Retry-After": "60"}, f"too_many_{who}"
    )


def _address(request: Request) -> str:
    """Who is asking, for the request limit only; never logged. The platform's
    front door adds the caller's address last, after anything the caller made up."""
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    return forwarded[:64] or (request.client.host if request.client else "")


def _app_version(agent: str) -> str | None:
    """The app's own version, from the User-Agent of Anthropic's Swift package."""
    match = _APP_VERSION.search(agent[:300])
    return match.group(1)[:20] if match else None


async def _body(request: Request, limit: int) -> bytes:
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_SECONDS):
            async for piece in request.stream():
                body += piece
                if len(body) > limit:
                    raise Problem(
                        413, "request_too_large", "the request is too large", reason="too_large"
                    )
    except (TimeoutError, ClientDisconnect):
        raise Problem(
            408, "invalid_request_error", "the request did not arrive", reason="did_not_arrive"
        ) from None
    return bytes(body)


async def _fields(request: Request) -> dict[str, Any]:
    raw = await _body(request, SIGN_IN_BYTES)
    try:
        value = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise Problem(
            400, "invalid_request_error", "the body is not a JSON object", reason="not_json"
        )
    return value


# ---------------------------------------------------------------- the routes

router = APIRouter()
Work = Callable[[Gateway, Request, str], Coroutine[Any, Any, Response]]


def _get(app: Any) -> Gateway | None:
    """The one gateway of this process, made on first use. None when switched off."""
    if getattr(app.state, "gateway", None) is None:
        settings = Settings.from_env(os.environ)
        if settings is None:
            return None
        client = httpx.AsyncClient(
            transport=app.state.transport,
            # Read: the longest silence inside a reply. Anthropic sends pings.
            timeout=httpx.Timeout(60.0, connect=10.0),
            follow_redirects=False,
            trust_env=False,
        )
        app.state.gateway = Gateway(settings, client)
    return app.state.gateway


async def _answer(request: Request, step: str, work: Work) -> Response:
    request_id = f"gw_{uuid.uuid4().hex}"
    gateway: Gateway | None = None
    try:
        try:
            gateway = _get(request.app)
        except providers.ConfigError as exc:
            _log(
                "not_configured", request_id=request_id, missing=exc.missing, invalid=exc.invalid
            )
            raise _unavailable("the gateway is not set up") from None
        if gateway is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            return await work(gateway, request, request_id)
        except signin.Revoked:
            raise Problem(
                403,
                "permission_error",
                f"{MARK_REVOKED}: this install was turned off",
                reason="revoked",
            ) from None
        except signin.TooMany:
            raise _too_many("new_installs" if step == "register" else "challenges") from None
        except StoreError:
            _log("store_failed", request_id=request_id)
            raise _unavailable("the gateway could not reach its records") from None
    except Problem as problem:
        if gateway is not None:
            gateway.refused(request, step, problem, request_id)
        status, headers = problem.status, problem.headers
        body = _envelope(problem.kind, problem.message, request_id)
    except Exception as exc:  # noqa: BLE001 - the last line of defence
        # The class name only: a message could hold part of a request.
        _log("internal_error", request_id=request_id, error=type(exc).__name__)
        status, headers = 500, {}
        body = _envelope("api_error", f"{MARK_UNAVAILABLE}: something went wrong", request_id)
    return JSONResponse(
        body,
        status_code=status,
        headers={**headers, "Cache-Control": "no-store", "X-Request-Id": request_id},
    )


def _json(body: dict[str, Any]) -> Response:
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


async def _challenge(gateway: Gateway, request: Request, request_id: str) -> Response:
    if not gateway.sign_in_limit.allow(_address(request)):
        raise _too_many("address")
    fields = await _fields(request)
    try:
        text = gateway.signin.challenge(fields.get("key_id"))
    except attest.AttestError:
        raise Problem(
            400, "invalid_request_error", "key_id is not a key ID", reason="key_id"
        ) from None
    return _json({"challenge": text, "expires_in": signin.CHALLENGE_SECONDS})


async def _register(gateway: Gateway, request: Request, request_id: str) -> Response:
    if not gateway.sign_in_limit.allow(_address(request)):
        raise _too_many("address")
    fields = await _fields(request)
    try:
        await gateway.signin.register(
            fields.get("key_id"), fields.get("attestation"), fields.get("challenge")
        )
    except attest.AttestError as exc:
        raise Problem(
            400, "invalid_request_error", "the attestation was refused", reason=exc.reason
        ) from None
    _log("registered", request_id=request_id)
    return Response(status_code=204)


async def _session(gateway: Gateway, request: Request, request_id: str) -> Response:
    if not gateway.sign_in_limit.allow(_address(request)):
        raise _too_many("address")
    fields = await _fields(request)
    try:
        token = await gateway.signin.session(
            fields.get("key_id"), fields.get("assertion"), fields.get("challenge")
        )
    except signin.UnknownKey:
        raise Problem(
            401,
            "authentication_error",
            f"{MARK_UNKNOWN_KEY}: register this key first",
            reason="unknown_key",
        ) from None
    except attest.AttestError as exc:
        raise Problem(
            401, "authentication_error", "the sign-in was refused", reason=exc.reason
        ) from None
    return _json({"token": token, "expires_in": signin.SESSION_SECONDS})


async def _status(gateway: Gateway, request: Request, request_id: str) -> Response:
    caller = await gateway.caller(request)
    spent = await gateway.ledger.status(caller.app, caller.install)
    return _json(
        {
            name: {"spent_usd": row["spent"] / 1e6, "limit_usd": row["cap"] / 1e6}
            for name, row in spent.items()
        }
    )


@router.post("/attest/challenge")
async def challenge(request: Request) -> Response:
    return await _answer(request, "challenge", _challenge)


@router.post("/attest/register")
async def register(request: Request) -> Response:
    return await _answer(request, "register", _register)


@router.post("/session")
async def session(request: Request) -> Response:
    return await _answer(request, "session", _session)


@router.get("/status")
async def status(request: Request) -> Response:
    return await _answer(request, "status", _status)


@router.post("/ai-gateway/anthropic/v1/messages")
async def model_call(request: Request) -> Response:
    return await _answer(request, "call", Gateway.model_call)
