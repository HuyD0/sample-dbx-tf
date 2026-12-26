# Cloud foundations

What my projects share on Azure, Databricks and Google Cloud, all in Terraform. It can be
destroyed and rebuilt. Each folder has its own state, and each is built from what the ones
before it recorded, so nothing needs editing after a rebuild.

| Order | Folder | What it makes | Deployed by |
|---|---|---|---|
| Once | [`bootstrap/`](bootstrap/README.md) | State storage, the admins group, the pipeline's identity, this repo's GitHub protections | You, from your machine |
| 1 | [`azure/`](azure/README.md) | Databricks workspace and its storage | You |
| 2 | [`foundry/`](foundry/README.md) | Microsoft Foundry: the models, the gateway's identity, a budget | You |
| 3 | [`databricks/`](databricks/README.md) | Catalog, schemas, SQL warehouse, who may use what | You |
| 4 | [`databricks-gateway/`](databricks-gateway/README.md) | The AI gateway's provider and model services | `gateway` workflow on every merge, or you |
| 5 | [`ai-gateway-foundation/`](ai-gateway-foundation/README.md) | Optional, and kept: the personal AI gateway's identity, which the model providers trust, and its address | You, once |
| 6 | [`ai-gateway/`](ai-gateway/README.md) | Optional: the gateway itself, its spend tables and its traces | You, after the console steps |
| 7 | [`gcp/`](gcp/README.md) | Google project with a budget, and Gemini access from Azure without keys | You, once it is configured |

These folders are infrastructure only. Code that runs on it is kept apart:

| Folder | What it is | Goes live with |
|---|---|---|
| [`services/ai-gateway/`](services/ai-gateway/README.md) | The program inside the personal AI gateway's container | `make deploy WHAT=services/ai-gateway`, from your machine |

The apps are not here. BotLane, BotLane Play and Daily Drill each have a repo of their own, and an app's own
infrastructure stays in that repo, under `infra/`.

New here? Read [how it fits together](docs/ARCHITECTURE.md), then [why it is built this way](docs/DECISIONS.md).
Unfamiliar words are in the [glossary](docs/GLOSSARY.md). Changing something? See [common changes](docs/MAINTAINING.md).

Want to learn from it? Take the [guided tour](docs/LEARN.md): Terraform, sign-in without passwords, and `azurerm` against `azapi`, using this repo's own code.

Every folder except `gcp/` has been built. What has not been proven yet is listed in [`DECISIONS.md`](docs/DECISIONS.md#not-proven-yet).

## One set of commands

The same verbs work for every folder. `WHAT` says which one, and `make help` lists them.

| Command | Infrastructure, such as `WHAT=azure` | Code, such as `WHAT=services/ai-gateway` |
|---|---|---|
| `make check` | Format, validity and tests, offline | Tests and a scan for private details, offline |
| `make plan` | What a deploy would change | What is live, and what a deploy would put there |
| `make deploy` | Applies it, after you type `yes` | Builds it and makes it live, after you type `yes` |
| `make rollback` | None: undo the commit and deploy again | Goes back to the build in `TO=<commit>` |
| `make destroy` | Removes it, after you type `yes` | None: destroy what it runs on |
| `make logs` | None | [What went wrong lately](services/ai-gateway/docs/LOGS.md), or all about one request |

`make sync` and `make query` copy the AI traces to your Mac and [query them for nothing](docs/TRACES.md).
[What costs money](docs/COSTS.md) says what to ask about before running it.

GitHub runs these same commands, so a workflow says when and for which folder, and the `Makefile` says what
happens. [`stack.sh`](stack.sh) does the work for infrastructure.

## Build, destroy, rebuild

You need Terraform 1.9 or newer, the Azure, Databricks and GitHub CLIs, and Python 3. You must be Owner of
the Azure subscription, Global Administrator in Entra ID, a Databricks account admin, and admin of the
GitHub repo, which must already have the name in `settings.json`.

```shell
az login && gh auth login
make bootstrap            # once
make plan                 # what would change, without changing it
make deploy WHAT=all      # everything, in order
make destroy WHAT=all     # everything, in reverse; bootstrap stays
make deploy WHAT=gcp      # only the folder you name
```

Terraform shows its plan at every folder and waits for you to type `yes`. If a step fails, fix
the cause and run the same command again.

- **`make destroy` deletes all data** in the workspace, its catalog, Foundry and the Google project. Do not
  keep the only copy of anything there.
- That includes Daily Drill's progress, prompts and traces. Its progress cannot be recreated: export it first.
  See [after a rebuild](databricks/README.md#daily-drill-after-a-rebuild).
- `ai-gateway-foundation/`, `ai-gateway/` and `gcp/` are skipped until their `terraform.tfvars` exists.
- `make settings-save` copies those files to the state storage, and `make settings-restore` gets them back.
- `make destroy WHAT=all` leaves `ai-gateway-foundation/` alone. Rebuilding it would break the gateway's sign-in to Anthropic and OpenAI.
- **The workspace gets a new address on every rebuild.** Daily Drill must be given the new one, and `make deploy WHAT=ai-gateway` gives it to the gateway:
  `terraform -chdir=databricks output -raw workspace_host`
- While things are down, the `gateway` workflow fails. That is expected.

## Deploying from GitHub

After `bootstrap`, GitHub Actions deploys the model services. Everything else you build from your own machine
with `make`. No passwords or keys are stored: Azure and Databricks trust GitHub's own token, only for
this repo, and only after you approve the job.

| Workflow | Runs | Can sign in to a cloud? |
|---|---|---|
| `checks` | On every pull request, for the folders it changes. On `main`, for all of them | **No.** Offline tests only, so a pull request from a stranger is harmless |
| `gateway` | When a change to `databricks-gateway/` is merged | Yes, after approval, as an identity that can change only the gateway |

1. Open a pull request. `main` accepts only pull requests whose checks passed.
2. Merge it.
3. If it changed `databricks-gateway/`, approve the `gateway` job. For any other folder, update your copy of
   `main` and run `make plan`, then `make deploy` with the folder's name.

This repo is public, so its logs are too: they show the names of things that change, not their IDs or values.
The `gateway` workflow refuses to delete or replace anything.

There is no pipeline for the other folders on purpose. It would have to be a Databricks account admin and
control the whole subscription, which is a lot to hand to GitHub for one person's deployments.

## Who uses this

| App | How it gets in | What it uses here |
|---|---|---|
| **Daily Drill** (`langgraph` repo) | A Databricks App. Databricks makes its identity, and its own bundle asks for what it needs | The workspace, the catalog, model service `gpt_mini` or Databricks' own Claude |
| **Phone apps** (`botlane`, `botlane-play`) | Not at all. They call the personal AI gateway, a small service with an Azure identity | A trace experiment each, which the gateway writes to |

The gateway calls the model providers itself, without keys, so the phone apps' model calls do not pass
through the Databricks gateway. Only their traces reach Databricks. It is built by `ai-gateway-foundation/`
and `ai-gateway/`. Its code is in [`services/ai-gateway/`](services/ai-gateway/README.md).

Do not add an app here just because it exists. Add something when an app needs it and cannot make it itself.

## How it is laid out

One subscription. Microsoft's guidance is a subscription per environment, and allows one
subscription when the same person runs every environment under the same rules, which is the case
here. The environment is in every name and tag, so a second one would not collide.

Inside it, a resource group holds things that are built and destroyed together:

| Resource group | Holds | Lifetime |
|---|---|---|
| `rg-tfstate-shared-eastus2` | Terraform state | Permanent |
| `rg-platform-dev-eastus2-<random>` | Databricks workspace and its storage | Rebuilt |
| `rg-ai-platform-dev-eastus2-<random>` | Microsoft Foundry and the gateway's identity for it | Rebuilt |
| `rg-ai-gateway-dev-eastus2` | The personal AI gateway: its identity and hosting environment (kept), and its container, storage and tables (rebuilt) | Permanent |
| each app's own | The app | The app's repo decides |

Entra ID is the one place that says who is in a group. Azure roles and Databricks both follow it.

Foundry's models are reached through the Databricks AI gateway only. That gives one place for
permissions, limits and usage. Apps cannot call Foundry directly.

## Names and tags

Shared settings, tags included, are in `settings.json`. Where state lives is in `backend.json`. Neither
holds secrets. Do not put personal details in names or tags.

Azure names follow Microsoft's
[convention](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-best-practices/resource-naming)
and [abbreviations](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-best-practices/resource-abbreviations):
`<type>-<workload>-<environment>-<region>-<instance>`. Things that are rebuilt get a random instance,
because deleted names stay reserved for a while.

| Thing | Pattern | Example |
|---|---|---|
| Resource group | `rg-...` | `rg-platform-dev-eastus2-a1b2c3` |
| Databricks workspace, access connector | `dbw-...`, `dbac-...` | `dbw-platform-dev-eastus2-a1b2c3` |
| Storage account (no hyphens, 24 characters) | `st...` | `stplatformdeveus2a1b2c3` |
| Foundry account | `aif-...` | `aif-ai-platform-dev-eastus2-a1b2c3` |
| Model deployment in Foundry | the model's own name | `gpt-5.4-mini` |
| Budget | `budget-<workload>-<environment>` | `budget-ai-platform-dev` |
| An app's identity | `id-<app>-<environment>-<region>` | `id-ai-gateway-dev-eastus2` |
| Container Apps environment, container app | `cae-...`, `ca-...` | `ca-ai-gateway-dev-eastus2` |
| Entra group | `sg-<workload>-<environment>-<role>` | `sg-platform-dev-admins` |
| A pipeline, in Entra and Databricks | `github-actions-<repo>-<GitHub environment>` | `github-actions-cloud-foundations-gateway` |
| Databricks-only group | `<workload>-<environment>-<role>` | `platform-dev-deployers` |
| Catalog | `<workload>_<environment>` | `platform_dev` |
| Schema | the app or purpose | `platform_dev.ai_gateway`, `platform_dev.ai_gateway_traces` |
| Credential, external location | `<catalog>_<purpose>` | `platform_dev_storage`, `platform_dev_foundry` |
| Gateway model service | the model's family, no version | `platform_dev.ai_gateway.gpt_mini` |
| Gateway provider service | `<provider>_provider` | `platform_dev.ai_gateway.foundry_provider` |
| Trace experiment | `/ai-gateway-traces/<app>` | `/ai-gateway-traces/botlane` |
| SQL warehouse | `<workload>-<environment>-<purpose>` | `platform-dev-shared` |
| Google project | `<workload>-<environment>-<random>` | `ai-platform-dev-a1b2c3` |

Unity Catalog names use underscores so that SQL needs no quotes. A model service is named after
the family so that moving it to a newer model changes nothing in the apps.

Everything that can be tagged carries the same six: `workload`, `env`, `owner`, `cost_center`,
`managed_by`, `repo`. On Google they are labels. Schemas set their own `workload`,
and model services are tagged with their `provider`.

## Who can do what

No identity made here has a password or a key. Permissions go to groups.

| Who | Is | Can do |
|---|---|---|
| You | Subscription Owner, Databricks account admin | Everything. Approves every deployment |
| `sg-platform-dev-admins` | You, and anyone in `admins` | Administer the workspace, own the catalog, build in Foundry |
| `platform-dev-deployers` | The `gateway` workflow | Manage the `ai_gateway` schema and use the Foundry credential |
| The personal AI gateway | `id-ai-gateway-dev-eastus2` | Write to its trace experiments and its spend tables, use the shared warehouse. No model service |
| Daily Drill | An identity Databricks makes | What its own bundle asks for |
| `dbac-platform-...` | The workspace | Data on one storage account |
| `dbac-ai-platform-...` | The gateway | Call OpenAI models on one Foundry account |

On Azure the gateway pipeline can read all state and write only its own.

Rules for anything added later:

- One identity per app or pipeline, never shared. Sign-in links instead of passwords.
- Give a role on the one resource or schema that needs it, not on the subscription or catalog.
- A workflow that hands out permissions waits for approval and runs only from `main`. Pull requests never sign in.

**Know this:** your GitHub account can approve changes to the model services, so protect it with a passkey or
two-factor sign-in.
Do not put secrets in Terraform state: the gateway pipeline can read it.

## Checks

```shell
make check                  # everything
make check WHAT=azure       # one folder
make check WHAT=scripts     # shellcheck, and the tests of stack.sh and the Makefile
```

They sign in to nothing and need Terraform, Python 3.12 and Docker. The `checks` workflow runs them for the folders
a pull request changes. A change to something shared, such as `settings.json`, checks every folder.
