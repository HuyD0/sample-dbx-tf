# Azure

One resource group, `rg-platform-dev-eastus2-<random>`, with the Databricks workspace, the storage
for its data.

| File | What it makes |
|---|---|
| `main.tf` | Resource group, storage, the workspace and the identity that links them |

```shell
make deploy WHAT=azure   # from the top folder
make destroy WHAT=all    # destroys the folders that depend on it first
```

- **Serverless workspace.** No virtual network and no NAT gateway, so nothing is billed for compute
  while it is idle. Storage costs cents. You pay for what you run. The trade-off: no classic clusters, so no
  Scala, R or your own network.
- **`azapi` for the workspace.** The `azurerm` provider cannot create serverless workspaces yet.
- **A forced delete.** A normal delete leaves the workspace's own catalog behind, with its data.
  Some people report it can stay listed even so. If you see an old one greyed out, a metastore admin can
  remove it with `databricks catalogs delete <name> --force`.
- **Serving endpoints keep billing for 7 days** after a workspace is deleted. If you made model
  serving or AI Search endpoints by hand, delete them before `make destroy`.
