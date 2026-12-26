# Personal AI gateway

A small service that calls Anthropic, OpenAI and Microsoft Foundry for the owner's own apps and records each
call as a trace in Databricks. It signs in everywhere as one Azure managed identity, so it stores no keys.
It sleeps when nobody calls it and then costs nothing.

Everything in this folder can be destroyed and built again. Who the gateway is, and its address, live in
[`ai-gateway-foundation/`](../ai-gateway-foundation/README.md), which stays.

| File | What it makes |
|---|---|
| `main.tf` | One container app, at most one copy, and its settings |
| `storage.tf` | A storage account without keys, the spend tables, and the gateway's right to use those tables |
| `databricks.tf` | The gateway as a Databricks service principal, a trace schema, an experiment per app, and its access to them |

## Build it

In order. Each step needs the one before.

1. `make bootstrap` and `make deploy WHAT=all`: the workspace, catalog and warehouse this folder uses.
2. `make deploy WHAT=ai-gateway-foundation`
3. [The console steps](../docs/ai-gateway/CONSOLE-STEPS.md) at Anthropic and OpenAI.
4. Fill in the settings and build:

```shell
cp ai-gateway/terraform.tfvars.example ai-gateway/terraform.tfvars
make plan WHAT=ai-gateway
make deploy WHAT=ai-gateway
terraform -chdir=ai-gateway output
```

This repo is public, so the lab IDs and the image go in `terraform.tfvars`, which Git ignores. That is also why
GitHub Actions does not deploy this folder: it never sees that file.

## Know this

- **New version of the service.** Its code is in [`services/ai-gateway/`](../services/ai-gateway/README.md), and
  `make deploy WHAT=services/ai-gateway` changes the app's image. Terraform sets the image
  only when it first makes the app, and leaves it alone afterwards.
- **Traces.** Each app in `traced_apps` gets an experiment under `/ai-gateway-traces` and four tables
  in `platform_dev.ai_gateway_traces`. The link between the two is fixed when the experiment is made.
- **Destroying it deletes the traces, the spend counters and the list of phones.** Phones register again by
  themselves, and one you had turned off can too. The address stays the same. The experiment IDs are new, and
  the gateway is given them by the same `make deploy`.
- **Which model answers.** `models.auto.tfvars` says, for all features or for one. It is committed. The right to
  call Foundry is made when a chosen model is there, and removed when none is.
  See [changing a model](../docs/MAINTAINING.md#changing-a-model).
- **Which apps may call.** `apps` lists them with their Apple identity, and `limits` holds the spending limits.
  With no apps listed, the service answers none.
- **Phones and spend counters.** The service finds them through `SPEND_STORAGE_ACCOUNT` and `SPEND_TABLE`. It signs
  in to the table with its identity; there is no key.
- **Testing the labs.** The labs trust only the container's identity, so only the container can test them. The
  test version of the service has routes for that, which stay off until it gets a `PROBE_TOKEN` of at least 32
  characters. Set it with the Azure CLI, never with Terraform, which would save it in its state.
  Remove the setting afterwards.
- **Express does not let go of a secret.** When one was removed from the app, Azure reported success and kept it
  (seen December 2026), and `plan` did not show it. Overwrite the value with a harmless one, and check.
- **The shared warehouse** is needed to read traces, not to write them. This folder owns its whole
  permission list.

## Why express mode

Asleep to answered took about 7 seconds in express, against 23 to 35 in the standard mode. In
exchange it has no Key Vault references, custom domains, built-in sign-in, client certificates,
sidecars, init containers or system-assigned identities, so none are used here.
[What express supports](https://learn.microsoft.com/azure/container-apps/express-overview)
