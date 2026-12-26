# Working rules for the gateway service

These apply to this folder, for people and for coding agents. Read [docs/GATEWAY.md](docs/GATEWAY.md) before changing anything: it says what the service does and what is unproven.

The repo is public. So is the image, and the code in it.

## Rules

1. **Nothing personal in this folder.** No names, e-mail addresses, home-folder paths, or real resource names. No tenant, subscription, object or client IDs. Each of those is an environment variable, set by Terraform in `ai-gateway/`, with a placeholder in an example file. The all-zero GUID is the placeholder for an ID.
2. **No keys, anywhere.** No provider API keys or tokens in code, tests, examples, docs or commit messages. The service signs in to providers with its Azure identity. Do not paste a token into a terminal command that is saved in history, and do not print one.
3. **Tests run offline.** `make check` must pass with no network to Azure or a provider, and with no sign-in. Fake the provider and the identity endpoint. (The first run downloads the Python packages; that is the only network use.)
4. **Infrastructure is never applied without the owner's yes.** Do not run `terraform apply`, an `az` command that creates or changes something, `docker push`, or a deploy. `terraform fmt`, `terraform validate` and `terraform plan` are fine. Say what a change would create and wait.
5. **Never guess how a provider or SDK works.** Look it up in the provider's documentation and name the page. If something could not be confirmed, say so in a comment and in the hand-over note.
6. **Plain words.** Short sentences in docs and comments. Say what a thing does and why, not how clever it is.
7. **Small and plain code.** Python 3.12, FastAPI and httpx. Add a package only when it is needed, and pin it.
8. **Logs hold no request text and no tokens.** This matters from the first line of code, because logs are a second place text can leak.
9. **Do not commit or push unless asked.**

## Before handing work over

```
make check WHAT=services/ai-gateway     # from the top folder
```

It runs the tests and the scrub (`tools/scrub.py`), which fails on IDs, e-mail addresses, home paths and key-shaped text. If the scrub flags a value that is public and the same for everyone, add it to `tools/scrub-allow.txt` with the reason. Do not add anything of the owner's there.

## Layout

| Path | What it holds |
|---|---|
| `service/` | The gateway: a FastAPI app (`service/app.py`), its Dockerfile and pinned requirements |
| `tests/` | pytest tests for the service; offline. `fake_apple.py` is a pretend Apple with real certificates |
| `tools/` | Deploying (`deploy.sh`) and the scrub, with no third-party packages |
| `docs/` | What the service does, and how to deploy it |

What it runs on is in `ai-gateway-foundation/` and `ai-gateway/`, at the top of the repo.
