# Databricks

What every use of the workspace needs. Built after `azure/` and `foundry/`, from what they recorded.

| File | What it makes |
|---|---|
| `main.tf` | Catalog `platform_dev` on our own storage, its schemas and tags, and a small SQL warehouse |
| `access.tf` | Groups, their permissions, and the gateway's credential for Foundry |

```shell
make deploy WHAT=databricks   # from the top folder
```

Destroying it deletes the catalog and everything in it.

The warehouse is the smallest size and stops after 5 idle minutes. It costs money only while it runs,
which includes a few minutes when it is first created.

## Access

| Who | In the workspace | In the catalog |
|---|---|---|
| `sg-platform-dev-admins` | Admin | Owns everything |
| `platform-dev-deployers` | User | Manages the `ai_gateway` schema and may use the Foundry credential |
| The personal AI gateway | User | Its own trace schema. Set up in [`ai-gateway/`](../ai-gateway/README.md), not here |
| Daily Drill | What Databricks Apps gives it | What its bundle asks for. Not managed here |

**Terraform owns the shared warehouse's whole permission list** (in `ai-gateway/`, once that is built). Anyone added by hand, or by another
repo's bundle, is removed on the next apply. That is why Daily Drill uses its own warehouse.

## Privacy

Traces should hold numbers, not what people typed, unless an app has decided otherwise. The personal AI gateway
is responsible for that. Databricks has two features that store full requests for its gateway:
inference tables and unified tracing. Check both before sending an app with private text through this gateway.

## Daily Drill after a rebuild

Its progress is in Lakebase, in this workspace, so export it **before** `make destroy WHAT=all`. Take the
connection string from **Lakebase > Connect**, and keep the file out of every repo:

```shell
pg_dump -Fc --schema=drill --no-owner --no-privileges -d "<connection string>" -f drill.bak
pg_restore -l drill.bak      # lists what was saved
```

After `make deploy WHAT=all`, from a fresh clone of the `langgraph` repo. A used clone keeps the old
workspace's settings, and they win over the ones you type:

```shell
databricks auth login --host "<workspace_host>" --profile platform-dev
uv run drill cloud port --profile platform-dev --catalog platform_dev --model system.ai.claude-haiku-5-5
```

That only checks. Add `--apply` to set it up and deploy, then load the progress back with
`pg_restore --data-only --schema=drill`, with the app stopped. The restore has not been rehearsed yet.
