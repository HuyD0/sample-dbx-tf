# Finding out what went wrong

From the top folder:

```shell
make logs                     # what went wrong in the last day
make logs SINCE=7d            # in the last seven days; h for hours, 30d at most
make logs ALL=1               # the good calls too
make logs ID=gw_<32 letters>  # everything about one request
```

It needs `az login` and `.env.deploy` ([DEPLOY.md](DEPLOY.md)). It only reads. New lines can take a few minutes to reach Azure, so it also asks the running container.

Every answer to a phone carries its request ID, in the `X-Request-Id` header and in the body of an error.

## The lines

| Line | Means |
|---|---|
| `call` | A request that got as far as the model. `outcome=ok` is a good one |
| `refused` | Turned away before that. `step` says where, `reason` says why |
| `cap_reached` | A spending limit is used up. `which` names it |
| `registered` | A new install signed up, or an old one did so again |
| `store_failed`, `settle_failed`, `unsettled` | The spending records could not be reached |
| `not_configured` | A setting is missing or wrong. It names the setting, never the value |
| `internal_error`, `trace_failed`, `warm_failed` | A fault of the gateway, or of what it depends on |

## Why a request was refused

| `reason` | Means | Usual cause |
|---|---|---|
| `no_session` | No token was sent, or not one of ours | The app did not sign in first |
| `session_over` | The 15 minutes are up | Normal. The app should sign in and ask again |
| `session_replaced` | The token is not this install's newest | Two parts of the app signed in at once |
| `unknown_install`, `unknown_key` | The records do not have this install | The records were rebuilt. The app should register again |
| `revoked` | You turned this install off | |
| `app_removed` | The app is no longer in the gateway's settings | |
| `model_not_allowed` | The app asked for a name that is not on its list | A new feature that was not added to `apps` |
| `too_many_address`, `too_many_install`, `too_many_new_installs`, `too_many_challenges` | A request limit | A loop in the app, or a stranger |
| `too_large`, `did_not_arrive`, `not_json` | The body | |
| `challenge`, `counter`, `environment`, `app` and other single words | Apple's proof did not hold ([attest.py](../service/attest.py)) | `environment`: the build did not come from TestFlight |
| A short sentence | What is wrong with the model request ([messages.py](../service/messages.py)) | The app sent something this gateway does not accept |

## What is not there

- **Questions and answers.** Only numbers and our own fixed words are written, and `make logs` prints only the fields on its list.
- **Failures on the phone before the gateway is reached.**
- **Some refusals during a flood.** Anyone on the internet can be refused, so at most 10 lines a minute are written for one reason and 60 for all.
- **Lines from after the daily limit** of 0.1 GB. Azure drops them until the next day.
