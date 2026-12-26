# Microsoft Foundry

One Foundry account for the environment, in its own resource group,
`rg-ai-platform-dev-eastus2-<random>`.

| What | Name | Notes |
|---|---|---|
| Account | `aif-ai-platform-dev-eastus2-<random>` | API keys are switched off |
| Model | `gpt-5.4-mini` | Change the list with `models`. Pay per token: no cost until called |
| Gateway identity | `dbac-ai-platform-dev-eastus2-<random>` | What the Databricks AI gateway calls the model with |
| Budget | `budget-ai-platform-dev` | Emails at 50%, 80% and 100% of `monthly_budget`. It does not stop spending |

```shell
make deploy WHAT=foundry   # from the top folder
```

**Apps call the model through a gateway**, not here. Only the Databricks AI gateway's managed identity, the
admins and, when one of its models is chosen there, the personal AI gateway may call it. So there is no key and
no way round the gateways' limits.
`databricks/` registers that identity, and `databricks-gateway/` makes the entries.

There are no Foundry projects, because no app builds agents in Foundry. Add them when one does.

## Adding a model

Add it to `models` here, then to `model_services` in `databricks-gateway/gateway.auto.tfvars`. For the phone apps,
see [Changing a model](../docs/MAINTAINING.md#changing-a-model) instead of the second step.
Check first that the region offers it and that you have quota:

```shell
az cognitiveservices usage list -l eastus2 -o table
```
