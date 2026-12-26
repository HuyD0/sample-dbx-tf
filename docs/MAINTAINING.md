# Common changes

Each change is one or two lines in one file. Make it in a pull request. Once merged, update your
copy of `main` and run the command.

| I want to | Change | Then run |
|---|---|---|
| Put a new version of the personal AI gateway's code live | The code in [`services/ai-gateway/`](../services/ai-gateway/README.md), in a pull request | `make deploy WHAT=services/ai-gateway` |
| Change which model answers a phone feature | [`ai-gateway/models.auto.tfvars`](../ai-gateway/models.auto.tfvars), see [below](#changing-a-model) | `make deploy WHAT=ai-gateway` |
| Trace another app behind the personal AI gateway | Add it to `traced_apps` in `ai-gateway/terraform.tfvars` | `make deploy WHAT=ai-gateway` |
| Move a model service to a newer model | `model` on its line in `gateway.auto.tfvars`. For a Foundry model, add it to `models` in [`foundry/variables.tf`](../foundry/variables.tf) first | `make deploy WHAT="foundry databricks"` if Foundry changed. The gateway deploys itself on merge |
| Add a model service | A new line in `gateway.auto.tfvars`, named after the model's family | A pull request |
| Change how many requests an app may make | `requests_per_minute` in `gateway.auto.tfvars` | A pull request |
| Add an admin | `admins` in `bootstrap/terraform.tfvars`, which Git ignores because names do not belong in a public repo | `make bootstrap` |
| Change a tag, the region or the environment name | [`settings.json`](../settings.json) | `make deploy WHAT=all`. A new region or name rebuilds everything |
| Change the monthly budget | `monthly_budget` in `foundry/`, `monthly_budget` in `gcp/terraform.tfvars` | `make deploy WHAT="foundry gcp"` |
| Rename the GitHub repo | `github_repo` in `settings.json`, after renaming on GitHub | `make bootstrap` |
| Use newer provider versions | In the folder: `terraform init -upgrade`, then `terraform providers lock -platform=linux_amd64 -platform=darwin_arm64 -platform=windows_amd64` | The checks |

## Adding a provider to the gateway

1. In [`databricks-gateway/ai_gateway.tf`](../databricks-gateway/ai_gateway.tf) copy the `foundry` provider block. Name it `<provider>_provider`.
2. Give each entry in `model_services` a `provider`, and use it to pick the provider service.
3. Prefer a managed identity. If the provider only takes a key, never put it in a `.tf` or `.tfvars`
   file: Terraform writes it to its state.
4. Add a test in `tests/`.

## Adding a folder

1. Copy `versions.tf` from a folder that uses the same cloud, and give the backend its own `key`.
2. Read what you need from earlier folders with `terraform_remote_state`. Do not copy values.
3. Take names and tags from `settings.json`, following the table in the top README.
4. Add the folder to `FOLDERS` in `stack.sh`, in build order, and to `built_on` if a later folder reads it.
5. Give it a README and a test. `make` and the `checks` workflow find it by its `versions.tf`.

## Rules that keep it easy to maintain

- One place for each fact. Names and tags are in `settings.json`, gateway settings in
  `gateway.auto.tfvars`. Nothing is typed twice.
- Every promise has a test. If you change who can do what, change the test in the same commit.
- A comment says why, not what. Keep them short and in plain words.
- When a doc and the code disagree, fix the doc in the same change.
- When you prove something on the list in [`DECISIONS.md`](DECISIONS.md), take it off the list.

## Checks

```shell
make check                  # everything
make check WHAT=<folder>    # one folder
```

They need no sign-in and create nothing.

## Changing a model

The phone apps ask for a feature, such as `botlane-capture`, and the gateway decides which model answers. So a
change needs no new app.

Pick from the names in [`prices.py`](../services/ai-gateway/service/prices.py):

| Whose model | Written as | Example |
|---|---|---|
| Anthropic's | its own name | `claude-haiku-5-5` |
| OpenAI's, at OpenAI | `openai/<model>` | `openai/gpt-6-luna` |
| OpenAI's, in Microsoft Foundry | `foundry/<deployment>` | `foundry/gpt-5.4-mini` |

Google's come later.

1. If the model is not in that list, add its price from the lab's pricing page, merge it and run
   `make deploy WHAT=services/ai-gateway`. The gateway refuses a model without a price, so this comes first. One
   in Foundry must also be in `models` in [`foundry/`](../foundry/README.md). Before the first Foundry model is
   chosen, run `make deploy WHAT=foundry` once: it records the account's ID for the gateway.
2. Try it on one feature: a line in `by_feature`, in a pull request. Say why, with the test scores once there are any.
3. `make deploy WHAT=ai-gateway`, then use that feature on a phone. After the first Foundry model, wait a few
   minutes: Azure needs them to pass a new permission on.
4. To go back, undo the line and run the same command.

## Adding a service

Code goes in `services/<name>/`, with its own README, tests and a Makefile that has `check`, `plan`, `deploy`,
`rollback` and `logs`. The top Makefile and the `checks` workflow find it by that file. If its tests read a file in another folder,
add that file to [`changed-folders.sh`](../tools/changed-folders.sh). What it runs on goes in a Terraform folder at the top. An app with its own
releases keeps its own repo.
