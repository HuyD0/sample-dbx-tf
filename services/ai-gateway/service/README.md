# The probes, and the sign-in settings

What the gateway does for a phone is in [docs/GATEWAY.md](../docs/GATEWAY.md).
This page is about the small proofs ("probes") that show whether the risky
parts hold up on Azure Container Apps, and the settings for signing in to
Anthropic and OpenAI, which the gateway uses too.

## What answers

| Request | Answer |
|---|---|
| `GET /healthz` | `204`, empty. Always on. |
| `POST /probe/<name>` | Runs one probe. Only when `PROBE_TOKEN` is set and at least 32 characters long. |
| the gateway's paths | Only when `GATEWAY_APPS` is set. |
| anything else | `404` |

With `PROBE_TOKEN` unset, `/probe/...` answers `404` like any other missing
path. The built-in documentation pages (`/docs`,
`/openapi.json`) are switched off. A wrong method, or a path with a trailing
slash, gets the same `404` and never a redirect, so the service does not show
which paths exist.

A `PROBE_TOKEN` shorter than 32 characters counts as unset: the probes stay
off and answer `404`, even to the right token. Anyone can try tokens at full
speed and each success spends provider money, so the token must be too long
to guess. Spaces and a newline at either end of the stored value are dropped
before it is measured and compared.

## Running a probe

Send `Authorization: Bearer <PROBE_TOKEN>`. The token is compared in constant
time. A missing or wrong token gets `401` before anything else happens.

```
curl -sS -X POST -H "Authorization: Bearer $PROBE_TOKEN" https://<gateway address>/probe/cold
```

Every probe answers with the same shape:

```json
{
  "ok": true,
  "probe": "anthropic",
  "uptime_seconds": 3.2,
  "timings_ms": { "identity_ms": 41, "exchange_ms": 180, "total_ms": 1290 },
  "detail": { }
}
```

| Status | Meaning |
|---|---|
| `200` | The proof passed. `ok` is true. |
| `400` | The request asked for something the probe does not offer. |
| `401` | Missing or wrong probe token. |
| `404` | Probes are off, or there is no probe with that name. |
| `502` | A step failed: the identity endpoint or a provider refused or could not be reached. `detail.stage` says which step: `identity`, `exchange` or `call`. `internal` means the service hit something it did not expect; only the error's class name is given. |
| `503` | A setting is missing or not allowed. `detail.missing` and `detail.invalid` list the names, never the values. |

A probe never returns a token, the contents of a token, or the model's reply.

A provider's error text is shortened to 200 characters before it is returned.
First the token that was sent is removed from it: the whole token, any piece
of it 16 characters or longer, and anything else shaped like a JWT or an
`sk-` key. The error code, the request ID, the model name and the scope go
through the same cleaning and are cut to 80 plain characters. A piece of a
token shorter than 16 characters could still pass, and so could a claim
value a provider chose to spell out (an object ID, say).

No request follows a redirect, and proxy settings in the environment are
ignored, so a token only goes to the address it was meant for.

## The probes

### `cold`

Returns how long this process has been running (`uptime_seconds`). A small
number means the request woke a sleeping container. Time the request from the
caller's side as well: the difference between a cold and a warm call is the
cold start.

Every other probe also carries `uptime_seconds`, so one call to `anthropic`
on a sleeping container measures the whole path.

### `identity`

Asks Container Apps for the managed identity token and describes it:

- the **names** of its claims and header fields
- the host of `iss`, the value of `ver`, and its lifetime (`exp` minus `iat`) in seconds
- `has_jti`: whether it carries a `jti` claim
- `aud_form`: the shape of `aud`, not its value: `guid` (a bare client ID),
  `api_uri` (`api://...`) or `other`
- `aud_is`: how `aud` compares with the audience that was asked for:
  `requested_audience`, `requested_audience_without_api_prefix` or
  `something_else`
- `client_id_claim`: which claim holds the caller's client ID: `azp`
  (version 2 tokens) or `appid` (version 1)

No other value from the token is returned.

Why each matters:

- `ver` and the host of `iss` say whether the token is v1.0 or v2.0. The two
  have different issuers and audiences, and each provider's rule must match
  the one actually issued.
- The lifetime is expected to be about 86,400 seconds (24 hours). Anthropic
  refuses the token unless the issuer's maximum lifetime is raised to cover
  it. OpenAI does not say whether it accepts it; the `openai` probe finds out.
- `aud_form` and `aud_is` say what to type as the audience at each provider.
  The providers' guides disagree about it, and a wrong audience fails with
  almost no detail. `guid` with `requested_audience_without_api_prefix`
  means: enter the audience registration's bare client ID. `api_uri` with
  `requested_audience` means: enter the `api://...` URI.
- `client_id_claim` is the claim to use if a rule pins the client ID.
- `has_jti` matters because Anthropic treats a token with a `jti` as single
  use, and Azure hands back the same cached token for up to 24 hours. If this
  is ever true, the second exchange would fail.

By default it asks for Anthropic's audience. Add `?audience=openai` for
OpenAI's. Those are the only two choices; a caller cannot name an audience.

### `anthropic`

1. Fetches the identity token for `ANTHROPIC_WIF_AUDIENCE`.
2. Exchanges it at Anthropic (`POST /v1/oauth/token`) for a short-lived token.
3. Makes one streamed Messages call of at most 16 output tokens to
   `ANTHROPIC_MODEL`.

`detail` holds the token's lifetime and scope, the model that answered, the
stop reason, the token counts, and Anthropic's request ID. `timings_ms` holds
`identity_ms`, `exchange_ms`, and for the model call: `call_ttfb_ms` (reply
headers arrived), `call_first_event_ms` (first piece of the stream),
`call_first_text_ms` (first word of the answer) and `call_ms` (whole call).

When the exchange is refused, Anthropic always answers `401` with the message
"Authentication failed". The real reason is on the authentication history
page in the Claude Console.

### `openai`

The same three steps against OpenAI: the identity token for
`OPENAI_WIF_AUDIENCE`, the exchange at `https://auth.openai.com/oauth/token`,
and one streamed Responses call of at most 16 output tokens to `OPENAI_MODEL`,
with `store` set to false so OpenAI does not keep the response.

`detail.status` is `completed` or `incomplete`. `incomplete` is normal for a
reasoning model that runs out of its 16 tokens; the call was still accepted
and counted, which is what the probe is proving.

### What the probes do not prove

- **That usage draws on the plan's credit.** Check each provider's usage page
  after a successful call.
- **That another identity is refused.** Run the probe from a second container
  app that has a different identity and the same settings; it should get
  `502` at the `exchange` stage.
- **That a spending limit refuses calls.** Set the limit to a tiny amount at
  the provider, then run the probe; it should get `502` at the `call` stage
  (or `exchange`), with the provider's error code in `detail.error`.

## Settings

All of these are environment variables. None of them is a provider API key,
and the service never reads `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`.

### Set by Azure Container Apps

| Name | What it is |
|---|---|
| `IDENTITY_ENDPOINT` | Local address that hands out identity tokens. Present once an identity is attached. |
| `IDENTITY_HEADER` | Value that must be sent back to that address. Rotated by the platform. |

### The probe switch

| Name | Required | What it is |
|---|---|---|
| `PROBE_TOKEN` | no | A long random value, at least 32 characters. Set it to switch the probes on; leave it unset to switch them off. A shorter value is treated as unset. Treat it as a secret (a Container Apps secret, not a plain setting). |
| `PROBE_MAX_OUTPUT_TOKENS` | no | Output token limit for the model calls. Default and minimum 16 (OpenAI's minimum), maximum 256. |

### The identity

| Name | Required | What it is |
|---|---|---|
| `AZURE_CLIENT_ID` | for every probe except `cold` | Client ID of the user-assigned managed identity. Always sent with the token request, so the request can never fall back to a different identity. |

### Anthropic

| Name | Required | What it is |
|---|---|---|
| `ANTHROPIC_WIF_AUDIENCE` | yes | The `resource` to ask Azure for: the identifier URI of the audience app registration, `api://<app id>`. |
| `ANTHROPIC_FEDERATION_RULE_ID` | yes | The federation rule, `fdrl_...`. |
| `ANTHROPIC_ORGANIZATION_ID` | yes | The Anthropic organization's ID. |
| `ANTHROPIC_SERVICE_ACCOUNT_ID` | no | The rule's service account, `svac_...`. Sent only when set. |
| `ANTHROPIC_WORKSPACE_ID` | no | The workspace, `wrkspc_...`. Anthropic requires it when the rule covers more than one workspace. |
| `ANTHROPIC_MODEL` | yes | The model for the tiny call. Pick the cheapest one. |
| `ANTHROPIC_VERSION` | no | The `anthropic-version` header. Default `2026-10-21`. |
| `ANTHROPIC_BASE_URL` | no | Default `https://api.anthropic.com`. Must be `https://api.anthropic.com`, with or without a path. |

### OpenAI

| Name | Required | What it is |
|---|---|---|
| `OPENAI_WIF_AUDIENCE` | yes | The `resource` to ask Azure for: the Application ID URI of OpenAI's own audience app registration. |
| `OPENAI_IDENTITY_PROVIDER_ID` | yes | The Workload Identity Provider's ID at OpenAI. |
| `OPENAI_SERVICE_ACCOUNT_ID` | yes | The OpenAI service account's ID. |
| `OPENAI_MODEL` | yes | The model for the tiny call. Pick the cheapest one. |
| `OPENAI_TOKEN_URL` | no | Default `https://auth.openai.com/oauth/token`. Must be on `https://auth.openai.com`. |
| `OPENAI_BASE_URL` | no | Default `https://api.openai.com/v1`. Must be on `https://api.openai.com`. |

The three address settings can change the path only. Another host, plain
`http`, another port, a user name or a query is refused with `503` and the
setting's name in `detail.invalid`, before any token is fetched. A wrong or
hostile setting therefore cannot send a token somewhere else. The tests add
their fake hosts from inside the test code; no setting can.

## Files

| File | What it holds |
|---|---|
| `app.py` | The routes, the probe token check, and the four probes. |
| `identity.py` | The identity token fetch, and the safe description of a token. |
| `providers.py` | The two exchanges and the two tiny model calls. |
| `gateway.py` | The gateway's paths, and the order of one model call. |
| `settings.py`, `prices.py` | The gateway's settings, and what models cost. |
| `attest.py`, `signin.py` | App Attest checks; challenges, devices and tokens. |
| `ledger.py`, `storage.py` | Spending limits, and the Azure table behind them. |
| `messages.py` | Checking a request and passing Claude's answer on. |
| `tokens.py`, `traces.py` | Short-lived tokens; the record of each call. |
| `requirements.txt` | Pinned packages for the container. |
| `Dockerfile` | Python 3.12 slim pinned by digest, a non-root user, port 8080. |

The provider calls are plain HTTP requests (httpx), not the providers' SDKs.
That keeps each step separately timed and lets the tests fake both providers.
OpenAI's SDK sample fetches the identity token from an address that Container
Apps does not offer, so a hand-written fetch was needed either way.

## Run and test

From `services/ai-gateway/`, `make check` runs the tests and `make run` serves on this
machine. By hand:

```
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r tests/requirements.txt
.venv/bin/python -m pytest tests
.venv/bin/python -m uvicorn service.app:app --port 8080
```

The tests are offline. They stand in for the Azure token endpoint and both
providers with a fake, so they prove the requests have the documented shape
and that failures are handled. They cannot prove a provider accepts them.

Build the image (the build context is this folder):

```
docker build -t ai-gateway service/
```

## Not confirmed from documentation

Each of these is something a real run of the probes settles:

- Whether an Azure managed identity token carries a `jti` claim (`identity` reports it).
- Whether OpenAI accepts a subject token with a 24-hour lifetime.
- Whether the token's `aud` is the `api://...` URI or the bare app ID. Anthropic's
  guide says v2.0 tokens carry the bare ID; OpenAI's guide says the URI. This
  service only sends the `resource`; the provider-side audience must be set to
  whatever a real token shows (`aud_form` and `aud_is` from the `identity` probe).
- The shape of an error from OpenAI's token endpoint. OpenAI's reference names
  the codes (`invalid_grant`, `invalid_subject_token`) but not the JSON, so
  the service reads both the OAuth shape and OpenAI's API shape.
- The exact error a provider returns once a spending limit is reached on
  this kind of token.
