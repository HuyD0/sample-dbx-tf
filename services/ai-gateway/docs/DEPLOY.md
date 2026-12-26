# Putting a new version live

From the top folder. For a change to the settings, limits or models, use `make deploy WHAT=ai-gateway` instead.

```
make plan WHAT=services/ai-gateway                    # what is live, and what a deploy would put there
make deploy WHAT=services/ai-gateway                  # the newest commit on GitHub's main
make rollback WHAT=services/ai-gateway TO=<commit>    # an earlier one, or TO=sha256:<digest>
```

The last two show what will change and wait for you to type `yes`.

## Once, on a new Mac

1. In `services/ai-gateway/`: `cp .env.deploy.example .env.deploy` and fill it in. Git ignores that file.
2. `az login`, and `docker login ghcr.io` with a GitHub token that may write packages.
3. Have Docker running.

## What `make deploy` does

1. Stops if there are uncommitted changes, or if this is not the newest commit on GitHub's `main`. So what is live is always on GitHub.
2. Runs `make check`.
3. Builds the image and starts Python in it once, to see that nothing is missing.
4. Asks you.
5. Pushes the image and gives the app that exact build, by digest. A tag can be moved; a digest cannot.
6. Waits until `/healthz` names the new commit (header `X-Gateway-Build`), a phone could ask for a challenge, and a model call without a session is refused.
7. If that does not happen within three minutes, puts the old build back and says so.

It ends with the `image` line for `ai-gateway/terraform.tfvars`. Terraform reads it only when it makes the app, but without it a rebuild would bring back an older version.

## What it does not check

- **A real model call.** Only a genuine iPhone app can get a session, so try the app after a deploy.
- **Problems on real phones.** Run `make logs` a while later ([LOGS.md](LOGS.md)).
- **Spending records and traces.** Look at `/status` in the app, and at the traces in Databricks.

If you stop it with Ctrl-C after typing `yes`, nothing is put back by itself. Use the `make rollback` line it printed.
A new build ends the old container, so an answer that is still running gets 15 seconds to finish.
