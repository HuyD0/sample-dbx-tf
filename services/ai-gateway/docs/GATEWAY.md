# The gateway service

What the service does for a phone, which settings it needs, and what is still unproven.

This is the first version: Claude only, for iPhone apps. It is deployed. An iPhone with a TestFlight build signed in and got an answer on 25 December 2026.

## What a phone calls

| Request | Body | Good answer |
|---|---|---|
| `GET /healthz` | none | `204`. Also used to wake the container |
| `POST /attest/challenge` | `{"key_id"}`, may be left out | `{"challenge", "expires_in": 300}` |
| `POST /attest/register` | `{"key_id", "attestation", "challenge"}` | `204` |
| `POST /session` | `{"key_id", "assertion", "challenge"}` | `{"token", "expires_in": 900}` |
| `POST /ai-gateway/anthropic/v1/messages` | Anthropic Messages, `"stream": true` | Claude's own event stream, unchanged |
| `GET /status` | none | this install's spending and limits, day and month |

The last two need `Authorization: Bearer <token>`. `key_id`, `attestation`, `assertion` and `challenge` are base64.

What the phone signs:

- To register: the SHA-256 of the challenge's bytes.
- For a session: the SHA-256 of the text `botlane-gateway-session-v1`, the challenge's bytes, and the key ID as text, joined.

## What the answers mean

Errors use Anthropic's shape: `{"type":"error","error":{"type","message"},"request_id"}`. The first word of the message tells cases apart.

| What happened | Status | Message starts with |
|---|---|---|
| Session missing, over or replaced | 401 | |
| Key not registered | 401 | `gateway_unknown_key` |
| Install turned off | 403 | `gateway_revoked` |
| A spending limit is used up | 429 | `gateway_cap_reached` |
| Too many requests, too many new installs today, or the lab is busy | 429 or 529 | |
| The gateway, its records or the lab cannot be reached | 500 to 504 | `gateway_unavailable` |
| The answer stopped early, inside a 200 stream | an `error` event | `gateway_stream_cut` |
| The request itself is refused | 400, 404, 408 or 413 | |

Why a request was refused is in the log, not in the answer: [LOGS.md](LOGS.md).

## How one call goes

1. The request limit, then the token. One read of the device's row says who it is and whether it is turned off.
2. The body is checked against a list of what the apps send. Web search, a second model, fast mode and other options that change the price are refused, and so are numbers of 1e15 and above or very close to zero.
3. The most the call could cost, measured on the bytes that will be sent, is added to four counters in one step. If any would pass its limit, the call is refused.
4. The call goes to Claude and the answer is passed on as it arrives.
5. When the final count arrives, the difference is given back. Then the last event is sent.
6. After the answer has been sent, one trace is written: numbers and fixed words only. A word from the lab that is not on our list is written as `other`.

A call is never sent twice. If the phone hangs up or the answer is cut before the final count came, the full reserved amount stays charged. If the records cannot be updated, the gateway tries again three times in the next half minute.

When Azure stops the container, running answers get 15 more seconds. Then they end with `gateway_stream_cut`.

Limits start again at midnight UTC, and monthly limits on the 1st.

## Settings

With `GATEWAY_APPS` unset the gateway is off and its paths answer `404`. The settings for signing in to Anthropic, Azure and Databricks are in [service/README.md](../service/README.md).

| Name | Default | What it is |
|---|---|---|
| `GATEWAY_APPS` | off | JSON, one entry per app: `{"play": {"app_id": "TEAMID1234.com.example.play", "models": ["play-planner"]}}`. Optional per app: `day_usd`, `trace_experiment` |
| `ANTHROPIC_MODEL` | required | The model behind every logical name. It must have a price in `service/prices.py` |
| `GATEWAY_MODELS` | none | JSON, to give one logical name another model: `{"play-planner": "claude-sonnet-5-6"}` |
| `SPEND_STORAGE_ACCOUNT`, `SPEND_TABLE` | required | The Azure table for devices and spending |
| `INSTALL_DAY_USD`, `INSTALL_MONTH_USD` | 1, 10 | Limits for one install of one app |
| `APP_DAY_USD` | 5 | Limit for one app, all installs together |
| `PROVIDER_MONTH_USD` | 90 | Limit at one lab, below the US$100 set at the lab itself |
| `NEW_INSTALLS_PER_DAY` | 20 | For each app |
| `MAX_OUTPUT_TOKENS`, `MAX_BODY_BYTES` | 16000, 8000000 | The largest request |
| `DATABRICKS_HOST`, `DATABRICKS_TRACE_EXPERIMENT_ID` | none | Where traces go. No experiment means no traces |
| `TRACE_ENVIRONMENT`, `TRACE_EDITION` | dev, personal | Two of the tags on every trace |

Traces can be filtered by these tags: `app`, `feature`, `logical_model`, `model`, `outcome`, `app_version`, `environment` and `edition`. MLflow's user field holds the install, a scrambled ID.

Apple team and bundle IDs are settings, never code: the image, and so the service code in it, is public.

## Turning one install off

Set `revoked` to true on its row in the table (partition `install`; the row's name starts with the `install` value in the trace). It takes effect on the next call. There is no command for this yet.

## Request limits

Each minute: 30 sign-in requests and 60 other requests from one address, and 60 from one install. The totals for everyone together are 3,000 sign-in requests, 20,000 other requests, and 600 from signed-in installs.

## Rules that must stay true

- **One copy.** Challenges and the request limits are kept in memory, so the container must run at most one replica. The spending limits do not depend on this.
- **No bypass.** Only TestFlight and App Store builds of the listed apps can register. An Xcode build cannot use the live gateway.

## Not proven yet

- That express mode waits 30 seconds between asking the container to stop and stopping it. That is the documented default for Container Apps.
- That a token is always at least one byte of text, which the worst-case price assumes. Anthropic does not state it.
- Which error Anthropic sends when the workspace's own monthly limit is used up. Its page says a plain 400, which the app sees as a refused request.

## Not built yet

`/feedback`, `/models`, the weekly copy of traces to the Mac, a command to list and turn off installs, alerts, Apple's fraud check (the receipt it needs is stored), OpenAI and Google.
