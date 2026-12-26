"""Shared test helpers. Every test here runs offline: all HTTP goes to an
httpx mock transport, never to Azure, Anthropic or OpenAI."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import httpx
import pytest

# Let `import service` work when pytest is started from any folder.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Made-up values. None of these is a real ID, token or address.
IDENTITY_ENDPOINT = "http://identity.test/msi/token"
IDENTITY_HEADER = "fake-identity-header"
CLIENT_ID = "11111111-1111-1111-1111-111111111111"
OBJECT_ID = "22222222-2222-2222-2222-222222222222"
TENANT_ID = "33333333-3333-3333-3333-333333333333"
ANTHROPIC_ACCESS = "sk-ant-oat01-FAKE-ACCESS-TOKEN"
OPENAI_ACCESS = "eyJ.FAKE-OPENAI-ACCESS-TOKEN.sig"
REPLY_TEXT = "MARKER-REPLY-TEXT"

ALL_SETTINGS = [
    "PROBE_TOKEN",
    "GATEWAY_APPS",
    "GATEWAY_MODELS",
    "SPEND_STORAGE_ACCOUNT",
    "SPEND_TABLE",
    "PROBE_MAX_OUTPUT_TOKENS",
    "IDENTITY_ENDPOINT",
    "IDENTITY_HEADER",
    "AZURE_CLIENT_ID",
    "ANTHROPIC_WIF_AUDIENCE",
    "ANTHROPIC_FEDERATION_RULE_ID",
    "ANTHROPIC_ORGANIZATION_ID",
    "ANTHROPIC_SERVICE_ACCOUNT_ID",
    "ANTHROPIC_WORKSPACE_ID",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_VERSION",
    "OPENAI_WIF_AUDIENCE",
    "OPENAI_IDENTITY_PROVIDER_ID",
    "OPENAI_SERVICE_ACCOUNT_ID",
    "OPENAI_MODEL",
    "OPENAI_BASE_URL",
    "OPENAI_TOKEN_URL",
    "FOUNDRY_ENDPOINT",
]

FULL_ENV = {
    "IDENTITY_ENDPOINT": IDENTITY_ENDPOINT,
    "IDENTITY_HEADER": IDENTITY_HEADER,
    "AZURE_CLIENT_ID": CLIENT_ID,
    "ANTHROPIC_WIF_AUDIENCE": "api://anthropic-audience",
    "ANTHROPIC_FEDERATION_RULE_ID": "fdrl_test",
    "ANTHROPIC_ORGANIZATION_ID": "00000000-0000-0000-0000-000000000000",
    "ANTHROPIC_SERVICE_ACCOUNT_ID": "svac_test",
    "ANTHROPIC_WORKSPACE_ID": "wrkspc_test",
    "ANTHROPIC_MODEL": "claude-test-model",
    "ANTHROPIC_BASE_URL": "https://anthropic.test",
    "OPENAI_WIF_AUDIENCE": "api://openai-audience",
    "OPENAI_IDENTITY_PROVIDER_ID": "idp_test",
    "OPENAI_SERVICE_ACCOUNT_ID": "sa_test",
    "OPENAI_MODEL": "gpt-test-model",
    "OPENAI_BASE_URL": "https://openai.test/v1",
    "OPENAI_TOKEN_URL": "https://auth.openai.test/oauth/token",
    "FOUNDRY_ENDPOINT": "https://foundry.test",
    "DATABRICKS_HOST": "https://databricks.test",
    "DATABRICKS_EXPERIMENT_ID": "4242",
}


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def make_jwt(claims: dict | None = None, **extra) -> str:
    """An unsigned token shaped like an Entra v2.0 managed identity token."""
    body = {
        "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
        "sub": OBJECT_ID,
        "oid": OBJECT_ID,
        "aud": "44444444-4444-4444-4444-444444444444",
        "tid": TENANT_ID,
        "azp": CLIENT_ID,
        "ver": "2.0",
        "iat": 1_800_000_000,
        "exp": 1_800_086_400,
    }
    if claims is not None:
        body = claims
    body = {**body, **extra}
    return f"{_b64({'alg': 'RS256', 'kid': 'k1', 'typ': 'JWT'})}.{_b64(body)}.c2ln"


def sse(*events: dict) -> bytes:
    """Encode events the way both providers stream them."""
    out = ""
    for event in events:
        out += f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
    return out.encode()


ANTHROPIC_STREAM = sse(
    {
        "type": "message_start",
        "message": {
            "id": "msg_test",
            "model": "claude-test-model",
            "usage": {"input_tokens": 14, "output_tokens": 1},
        },
    },
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "ping"},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": REPLY_TEXT}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 4}},
    {"type": "message_stop"},
)

OPENAI_STREAM = sse(
    {"type": "response.created", "response": {"id": "resp_test", "status": "in_progress"}},
    {"type": "response.output_text.delta", "delta": REPLY_TEXT},
    {
        "type": "response.completed",
        "response": {
            "id": "resp_test",
            "model": "gpt-test-model",
            "status": "completed",
            "usage": {
                "input_tokens": 12,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": 3,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 15,
            },
        },
    },
)


class FakeWorld:
    """Stands in for the Azure token endpoint and both providers.

    Each reply can be swapped by a test. Every request is kept in `seen`
    so a test can check exactly what was sent.
    """

    def __init__(self) -> None:
        self.identity_token = make_jwt()
        self.seen: list[httpx.Request] = []
        self.replies: dict[str, httpx.Response | Exception] = {}

    def reply(self, key: str, response: httpx.Response | Exception) -> None:
        self.replies[key] = response

    def handler(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.seen.append(request)
        key = self._key(request)
        if key in self.replies:
            reply = self.replies[key]
            if isinstance(reply, Exception):
                raise reply
            return reply
        return self._default(key)

    @staticmethod
    def _key(request: httpx.Request) -> str:
        host, path = request.url.host, request.url.path
        if host == "identity.test":
            return "identity"
        if host == "anthropic.test" and path == "/v1/oauth/token":
            return "anthropic_exchange"
        if host == "anthropic.test" and path == "/v1/messages":
            return "anthropic_call"
        if host == "auth.openai.test" and path == "/oauth/token":
            return "openai_exchange"
        if host == "openai.test" and path == "/v1/responses":
            return "openai_call"
        if host == "foundry.test" and path == "/openai/v1/responses":
            return "foundry_call"
        if host == "databricks.test" and path == "/api/2.0/mlflow/experiments/get":
            return "databricks_read"
        if host == "databricks.test" and path.endswith("/set-experiment-tag"):
            return "databricks_write"
        return "unknown"

    def _default(self, key: str) -> httpx.Response:
        if key == "databricks_read":
            return httpx.Response(
                200,
                json={"experiment": {"experiment_id": "4242", "lifecycle_stage": "active"}},
            )
        if key == "databricks_write":
            return httpx.Response(200, json={})
        if key == "identity":
            return httpx.Response(
                200,
                json={
                    "access_token": self.identity_token,
                    "expires_on": "1800086400",
                    "resource": "api://x",
                    "token_type": "Bearer",
                    "client_id": CLIENT_ID,
                },
            )
        if key == "anthropic_exchange":
            return httpx.Response(
                200,
                json={
                    "access_token": ANTHROPIC_ACCESS,
                    "token_type": "Bearer",
                    "expires_in": 600,
                    "scope": "workspace:inference",
                },
            )
        if key == "anthropic_call":
            return httpx.Response(
                200,
                content=ANTHROPIC_STREAM,
                headers={"content-type": "text/event-stream", "request-id": "req_a1"},
            )
        if key == "openai_exchange":
            return httpx.Response(
                200,
                json={
                    "access_token": OPENAI_ACCESS,
                    "issued_token_type": "urn:ietf:params:oauth:token-type:access_token",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "expires_at": 1_800_003_600,
                    "scope": "api.model.request",
                },
            )
        if key == "openai_call":
            return httpx.Response(
                200,
                content=OPENAI_STREAM,
                headers={"content-type": "text/event-stream", "x-request-id": "req_o1"},
            )
        return httpx.Response(599, text="test sent a request nowhere")

    def requests_to(self, key: str) -> list[httpx.Request]:
        return [r for r in self.seen if self._key(r) == key]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport())


@pytest.fixture
def world() -> FakeWorld:
    return FakeWorld()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test with none of the service's settings in the environment."""
    for name in ALL_SETTINGS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def fake_provider_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the fake providers' hosts through the service's host check.

    The deployed service only ever sends a token to the real provider hosts.
    The fakes live on .test names, so the tests add those names here. The
    real names stay in the sets, and every other rule (https, no user name,
    no other port) still applies to the fakes.
    """
    from service import providers

    monkeypatch.setattr(
        providers, "ANTHROPIC_HOSTS", providers.ANTHROPIC_HOSTS | {"anthropic.test"}
    )
    monkeypatch.setattr(
        providers, "OPENAI_TOKEN_HOSTS", providers.OPENAI_TOKEN_HOSTS | {"auth.openai.test"}
    )
    monkeypatch.setattr(
        providers, "OPENAI_API_HOSTS", providers.OPENAI_API_HOSTS | {"openai.test"}
    )
    monkeypatch.setattr(providers, "FOUNDRY_TEST_HOSTS", frozenset({"foundry.test"}))
    monkeypatch.setattr(providers, "DATABRICKS_TEST_HOSTS", frozenset({"databricks.test"}))


@pytest.fixture
def full_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    for name, value in FULL_ENV.items():
        monkeypatch.setenv(name, value)
    return dict(FULL_ENV)


@pytest.fixture
def anyio_backend() -> str:
    """Async tests run on asyncio, as the service does."""
    return "asyncio"
