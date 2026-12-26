"""The gateway service.

GET /healthz           always answers 204.
POST /probe/<name>     runs one proof. Only exists when PROBE_TOKEN is set.
the gateway's paths    see gateway.py. Only exist when GATEWAY_APPS is set.

With both settings unset (or a PROBE_TOKEN shorter than 32 characters), every
path other than /healthz answers 404.

Probes (see service/README.md for what each one proves):
    identity   fetch the managed identity token and describe it
    anthropic  identity token -> Anthropic token -> one tiny Messages call
    openai     identity token -> OpenAI token -> one tiny Responses call
    cold       how long this process has been running

A probe never returns a token, a token's claim values (other than the three
listed in identity.describe_token), or the model's reply text. Nothing here
logs any of those either.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import signal
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from . import gateway, identity, providers

# Set once when the process starts. The "cold" probe reports time since then.
STARTED = time.monotonic()

# httpx writes one INFO line per request with the full address, query string
# included (for the identity endpoint that is the audience and client ID).
# Keep those lines out of the log whatever level the server is started with.
logging.getLogger("httpx").setLevel(logging.WARNING)



class _NamesOnly(logging.Filter):
    """The server and Python write a failure's message to the log, and a message
    can hold part of a request. Keep the failure's class name only."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info:
            kind = record.exc_info[0] if isinstance(record.exc_info, tuple) else None
            record.msg, record.args = f"failure: {kind.__name__ if kind else 'unknown'}", ()
            record.exc_info = record.exc_text = None
        return True


for _name in ("uvicorn.error", "asyncio"):
    logging.getLogger(_name).addFilter(_NamesOnly())

# A probe token shorter than this is treated as not set. Anyone can try
# tokens at full speed and each success spends provider money, so the token
# has to be too long to guess.
MIN_PROBE_TOKEN_LENGTH = 32


def _tell_on_stop(running: gateway.Gateway) -> None:
    """Tell the gateway at once when the platform asks this process to stop. The
    server itself only does so after the last answer has ended."""
    loop = asyncio.get_running_loop()
    before = signal.getsignal(signal.SIGTERM)

    def stop(number: int, frame: Any) -> None:
        loop.call_soon_threadsafe(running.stop)
        if callable(before):
            before(number, frame)

    if callable(before):  # the server has set its own; without one, leave it alone
        signal.signal(signal.SIGTERM, stop)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Waking up is the slow part, so the gateway fetches its tokens at once
    # instead of when the first question arrives. A wrong setting must not stop
    # the service from starting; the gateway's paths report it.
    try:
        running = gateway._get(app)
    except providers.ConfigError as exc:
        gateway._log("not_configured", missing=exc.missing, invalid=exc.invalid)
        running = None
    if running is not None:
        running.spawn(running.warm())
        _tell_on_stop(running)
    yield
    if running is not None:
        await running.close()


# No /docs, /redoc or /openapi.json: nothing is reachable except the routes below.
# redirect_slashes=False: without it "/probe/cold/" answers with a redirect to
# "/probe/cold", which tells a stranger that the path exists.
app = FastAPI(
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
    lifespan=_lifespan,
)
app.include_router(gateway.router)

# Tests put an httpx mock transport here so no real network is used.
app.state.transport = None
app.state.gateway = None

NOT_FOUND = {"error": "not_found"}


def _http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=app.state.transport,
        timeout=httpx.Timeout(60.0, connect=10.0),
        follow_redirects=False,
        # Ignore proxy and certificate settings from the environment, so a
        # stray variable cannot send a token somewhere else.
        trust_env=False,
    )


def _probe_token_ok(request: Request, expected: str) -> bool:
    header = request.headers.get("authorization", "")
    scheme, _, given = header.partition(" ")
    if scheme.lower() != "bearer":
        return False
    # compare_digest takes the same time whether or not the values match.
    return hmac.compare_digest(given.strip().encode(), expected.encode())


class _Timer:
    """Collects how long each step took, in whole milliseconds."""

    def __init__(self) -> None:
        self.start = time.perf_counter()
        self.ms: dict[str, int | None] = {}

    async def step(self, name: str, work: Awaitable[Any]) -> Any:
        began = time.perf_counter()
        try:
            return await work
        finally:
            self.ms[name] = round((time.perf_counter() - began) * 1000)

    def done(self) -> dict[str, int | None]:
        self.ms["total_ms"] = round((time.perf_counter() - self.start) * 1000)
        return self.ms


def _uptime() -> float:
    return round(time.monotonic() - STARTED, 3)


AUDIENCE_SETTINGS = {
    "anthropic": "ANTHROPIC_WIF_AUDIENCE",
    "openai": "OPENAI_WIF_AUDIENCE",
}


class _BadRequest(Exception):
    """The caller asked for something the probe does not offer."""


def _audience_for(which: str) -> str:
    name = AUDIENCE_SETTINGS.get(which)
    if name is None:
        raise _BadRequest("audience must be anthropic or openai")
    value = os.environ.get(name, "")
    if not value:
        raise providers.ConfigError([name])
    return value


async def _probe_cold(request: Request, timer: _Timer) -> dict[str, Any]:
    return {"uptime_seconds": _uptime()}


async def _probe_identity(request: Request, timer: _Timer) -> dict[str, Any]:
    # ?audience=anthropic (default) or ?audience=openai picks which of the two
    # configured audiences to ask for. A caller cannot name any other audience.
    which = request.query_params.get("audience", "anthropic")
    audience = _audience_for(which)
    async with _http_client() as client:
        token = await timer.step(
            "identity_ms", identity.fetch_identity_token(client, audience)
        )
    return {"audience": which, "token": identity.describe_token(token, audience)}


async def _probe_anthropic(request: Request, timer: _Timer) -> dict[str, Any]:
    # ?mode=rich adds a picture and asks for a reply that follows a schema.
    mode = request.query_params.get("mode", "plain")
    if mode not in ("plain", "rich"):
        raise _BadRequest("mode must be plain or rich")
    config = providers.AnthropicConfig.from_env(os.environ)
    async with _http_client() as client:
        token = await timer.step(
            "identity_ms", identity.fetch_identity_token(client, config.audience)
        )
        exchanged = await timer.step(
            "exchange_ms", providers.exchange_anthropic(client, config, token)
        )
        call = await providers.call_anthropic(
            client, config, exchanged.access_token, rich=mode == "rich"
        )
    return _provider_detail(timer, exchanged, call)


async def _probe_openai(request: Request, timer: _Timer) -> dict[str, Any]:
    # ?pad=<n> adds n made-up numbers to the question, for the spend-limit proof.
    raw = request.query_params.get("pad", "0")
    if not raw.isdigit() or int(raw) > providers.MAX_PAD_WORDS:
        raise _BadRequest(f"pad must be a whole number up to {providers.MAX_PAD_WORDS}")
    config = providers.OpenAIConfig.from_env(os.environ)
    async with _http_client() as client:
        token = await timer.step(
            "identity_ms", identity.fetch_identity_token(client, config.audience)
        )
        exchanged = await timer.step(
            "exchange_ms", providers.exchange_openai(client, config, token)
        )
        call = await providers.call_openai(
            client, config, exchanged.access_token, pad_words=int(raw), nonce=time.time_ns()
        )
    return _provider_detail(timer, exchanged, call)


async def _probe_databricks(request: Request, timer: _Timer) -> dict[str, Any]:
    config = providers.DatabricksConfig.from_env(os.environ)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    async with _http_client() as client:
        token = await timer.step(
            "identity_ms",
            identity.fetch_identity_token(client, providers.DATABRICKS_RESOURCE),
        )
        result = await providers.check_databricks(client, config, token, stamp)
    timer.ms["read_ms"] = result.pop("read_ms")
    timer.ms["write_ms"] = result.pop("write_ms")
    return result


async def _probe_trace(request: Request, timer: _Timer) -> dict[str, Any]:
    env = dict(os.environ)
    name = "DATABRICKS_TRACE_EXPERIMENT_ID"
    if not env.get(name):
        raise providers.ConfigError([name])
    env["DATABRICKS_EXPERIMENT_ID"] = env[name]
    try:
        config = providers.DatabricksConfig.from_env(env)
    except providers.ConfigError as exc:
        invalid = [name if n == "DATABRICKS_EXPERIMENT_ID" else n for n in exc.invalid]
        raise providers.ConfigError(exc.missing, invalid) from exc
    async with _http_client() as client:
        token = await timer.step(
            "identity_ms",
            identity.fetch_identity_token(client, providers.DATABRICKS_RESOURCE),
        )
    from service import trace_probe

    result = await asyncio.to_thread(
        trace_probe.write_trace, config.host, token, config.experiment_id, "container"
    )
    for key in ("import_ms", "setup_ms", "write_ms"):
        timer.ms[key] = result.pop(key)
    return result


def _provider_detail(
    timer: _Timer, exchanged: providers.Exchanged, call: dict[str, Any]
) -> dict[str, Any]:
    # Move the call's own timings next to the other timings.
    timer.ms["call_ttfb_ms"] = call.pop("ttfb_ms")
    timer.ms["call_first_event_ms"] = call.pop("first_event_ms")
    timer.ms["call_first_text_ms"] = call.pop("first_text_ms")
    timer.ms["call_ms"] = call.pop("total_ms")
    return {
        "token_expires_in": exchanged.expires_in,
        "token_scope": exchanged.scope,
        **call,
    }


PROBES: dict[str, Callable[[Request, _Timer], Awaitable[dict[str, Any]]]] = {
    "cold": _probe_cold,
    "identity": _probe_identity,
    "anthropic": _probe_anthropic,
    "openai": _probe_openai,
    "databricks": _probe_databricks,
    "trace": _probe_trace,
}


@app.get("/healthz")
async def healthz() -> Response:
    # Which commit this is, so a deploy can tell the new build from the old one.
    build = os.environ.get("GATEWAY_BUILD")
    return Response(status_code=204, headers={"X-Gateway-Build": build} if build else None)


@app.post("/probe/{name}")
async def probe(name: str, request: Request) -> JSONResponse:
    # Stripped once, so a secret stored with a trailing newline still works.
    expected = os.environ.get("PROBE_TOKEN", "").strip()
    if len(expected) < MIN_PROBE_TOKEN_LENGTH:
        # Probes are switched off. Look exactly like a path that does not exist.
        return JSONResponse(NOT_FOUND, status_code=404)
    if not _probe_token_ok(request, expected):
        return JSONResponse(
            {"error": "unauthorized"},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    run = PROBES.get(name)
    if run is None:
        return JSONResponse(NOT_FOUND, status_code=404)

    timer = _Timer()
    status, ok = 200, True
    try:
        detail = await run(request, timer)
    except _BadRequest as exc:
        status, ok = 400, False
        detail = {"stage": "request", "error": str(exc)}
    except providers.ConfigError as exc:
        # Names of the settings only, never their values. 503: the probe
        # cannot run yet.
        status, ok = 503, False
        detail = {"stage": "config", "error": "not_configured", "missing": exc.missing}
        if exc.invalid:
            detail["invalid"] = exc.invalid
    except identity.IdentityError as exc:
        status, ok = 502, False
        detail = {"stage": "identity", "error": exc.reason, "status": exc.status}
    except providers.ProviderError as exc:
        status, ok = 502, False
        detail = exc.as_detail()
    except Exception as exc:  # noqa: BLE001 - the last line of defence
        # Something this code did not expect. Answer in the usual shape so
        # the owner still gets timings, and give the error's class name only:
        # its message could hold part of a reply.
        status, ok = 502, False
        detail = {"stage": "internal", "error": type(exc).__name__}

    return JSONResponse(
        {
            "ok": ok,
            "probe": name,
            "uptime_seconds": _uptime(),
            "timings_ms": timer.done(),
            "detail": detail,
        },
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


# A wrong method on a real path (405) is answered like a missing path too,
# so the service does not reveal which paths exist.
@app.exception_handler(404)
@app.exception_handler(405)
async def not_found(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(NOT_FOUND, status_code=404)
