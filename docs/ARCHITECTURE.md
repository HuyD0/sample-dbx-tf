# How it fits together

Read this first if you are new to the repo. It explains what is built, how a request travels
through it, and how each part proves who it is without a password.

## The picture

```mermaid
flowchart LR
  DD["Daily Drill<br/>(langgraph repo)"]
  BL["Phone apps"]
  FR["Personal AI gateway<br/>(ai-gateway/)"]

  subgraph dbx["Databricks workspace (azure/, databricks/)"]
    MS["gpt_mini<br/>model service"] --> PS["foundry_provider"]
    SY["system.ai Claude<br/>hosted by Databricks"]
    TR[("Trace tables<br/>platform_dev.ai_gateway_traces")]
  end

  F["Microsoft Foundry<br/>gpt-5.4-mini (foundry/)"]
  LAB["Anthropic, OpenAI"]
  G["Google Gemini (gcp/)<br/>off until configured"]

  DD -- "its Databricks identity" --> MS
  DD --> SY
  PS -- "managed identity, no key" --> F
  BL --> FR
  FR -- "Entra token, no key" --> LAB
  FR -. "managed identity, when chosen" .-> F
  FR -. "Entra token, no key" .-> G
  FR -- "traces" --> TR
```

There are two routes on purpose. Daily Drill lives inside Databricks, so it uses the gateway there.
Phones have no Databricks or Entra identity, so phone apps go through a small service of their own. That service, the personal AI gateway, is built by `ai-gateway-foundation/` and `ai-gateway/`. Its code is in [`services/ai-gateway/`](../services/ai-gateway/README.md).

## What happens when Daily Drill asks Foundry a question

1. Databricks gives the app a token for its own identity, which it made when the app was first deployed.
2. The app sends the request to `<workspace>/ai-gateway` with that token and the name
   `platform_dev.ai_gateway.gpt_mini`.
3. Databricks checks that this identity may see the catalog and schema and may call that model service.
   The app's bundle asked for those rights when it was deployed.
4. The gateway counts the request against the app's limit and records the usage.
5. The model service hands the request to `foundry_provider`, the only thing that can sign in to
   Foundry. It uses a managed identity.
6. The answer comes back the same way.

The app never holds a Foundry credential, and cannot skip the gateway: it has no role on Foundry.

## Who proves what to whom

Nothing here uses a stored password or key. Each arrow is a different way of proving identity:

| From | To | How | Made in |
|---|---|---|---|
| You | Azure, Databricks | `az login` | |
| GitHub Actions | Azure | Federated credential on an Entra app: Azure trusts GitHub's token for this repo and one approved environment | `bootstrap/` |
| GitHub Actions, `gateway` | Databricks | Federation policy on a Databricks service principal: the same idea on the Databricks side | `bootstrap/` |
| Daily Drill | Databricks | Its own Databricks identity, made by Databricks Apps | `langgraph` repo |
| The personal AI gateway | Databricks | Entra token of its managed identity. Databricks on Azure accepts Entra tokens, so no federation policy is needed | `ai-gateway/` |
| Databricks | Its storage | Managed identity of an access connector | `azure/` |
| The gateway | Microsoft Foundry | Managed identity of a second access connector, registered as a Unity Catalog service credential | `foundry/`, `databricks/` |
| The personal AI gateway | Anthropic, OpenAI | Workload identity federation: they trust its Entra token. Set up by hand in their consoles | `ai-gateway-foundation/`, [console steps](ai-gateway/CONSOLE-STEPS.md) |
| The personal AI gateway | Microsoft Foundry | Entra token of its managed identity, with the right to call OpenAI's models there. Only while a chosen model is in Foundry | `ai-gateway/` |
| The personal AI gateway, later | Google | The same: Google trusts its Entra token | `gcp/` |

A **federation policy** is only needed when the caller's token comes from somewhere the receiver
does not already trust. GitHub is such a place for both Azure and Databricks. Entra ID is not,
for Azure Databricks.

## From a change to the cloud

```mermaid
flowchart LR
  PR["Pull request"] --> CH["checks<br/>offline, no sign-in"] --> M["merge to main"]
  M -- "databricks-gateway/ changed" --> A1{"You approve"} --> GW["gateway workflow<br/>can change the gateway only"]
  M -- "any other folder" --> ST["you, with make<br/>plan, then deploy"]
  GW --> C["Azure and Databricks"]
  ST --> C
```

## Why the folders are separate

Each folder is a Terraform "root": it has its own state file and is applied by itself. A later
folder reads what an earlier one recorded, through `terraform_remote_state`.

```mermaid
flowchart LR
  B["bootstrap<br/>(stays)"] --> AZ["azure"] --> DB["databricks"] --> GW["databricks-gateway"]
  B --> FO["foundry"] --> DB
  B --> DB
  B --> AG["ai-gateway"]
  AZ --> AG
  DB --> AG
  AF["ai-gateway-foundation<br/>(stays)"] --> AG
  AF -. "looked up by name" .-> GCP["gcp"]
```

This is why the order matters, and why `stack.sh` exists: it applies them in order and destroys
them in reverse. Splitting them buys three things:

- A mistake in one folder cannot destroy what another folder owns.
- The pipeline that runs on every merge owns one folder and cannot change its own permissions.
- A workspace must exist before Terraform can sign in to it, so the workspace and what goes
  inside it cannot share one apply.

## What to read next

- [`LEARN.md`](LEARN.md): a guided tour of the ideas used here, with things to try.
- [`../README.md`](../README.md): how to build it, the names, who can do what.
- [`DECISIONS.md`](DECISIONS.md): why it is built this way, and what has not been proven yet.
- [`MAINTAINING.md`](MAINTAINING.md): how to make the common changes.
- [`GLOSSARY.md`](GLOSSARY.md): the words used here.
- Each folder's README, then its `.tf` files. Every file starts with a comment saying what it is for,
  and every folder has `tests/` showing what it promises.
