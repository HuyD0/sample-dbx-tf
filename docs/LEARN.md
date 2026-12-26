# Learn from this repo

A guided tour for someone new to Terraform or to cloud sign-in. Each stop explains one idea, shows
where this repo uses it, and gives you something to try. Nothing under "Try" changes the cloud; stop 7
has you edit one local file and undo it. Read [how it fits together](ARCHITECTURE.md) first, and keep the [glossary](GLOSSARY.md) open.

Run commands from the repo's top folder, with Terraform 1.9 or newer installed. The real plans work only for
someone with access to this repo's own Azure subscription: sign in with `az login`, then get the ignored
settings files with `make settings-restore`. Everyone else can read the code and run the tests in
stop 7, which need no account.

## 1. Terraform in one loop

You write what should exist. Terraform compares three things: your files, its **state** (what it built
before), and what is really in the cloud. The difference is the **plan**. Applying makes the plan real.

A second plan straight after an apply should say `no changes`. If it does not, something is not described
correctly. That check found the problem in stop 3.

**Try:** `make plan WHAT=azure`. The signs are `+` create, `~` change in place, `-` delete.
A `-/+` or `+/-` is a replacement: the old one goes, with its data.

**Look at:** [`azure/main.tf`](../azure/main.tf). Read the `azurerm_storage_account` block. With access, you can find that
account in the Azure portal.

## 2. Folders that build on each other

Each folder has its own state. A later folder reads an earlier one's outputs instead of having values copied in.

**Look at:** `workspace_host` in `databricks/outputs.tf`, then `DATABRICKS_HOST` in
[`ai-gateway/main.tf`](../ai-gateway/main.tf). Nobody typed that address. When the workspace is rebuilt and
gets a new one, the next `make deploy` passes it on.

**Try:** read `built_on` in [`stack.sh`](../stack.sh). It is why you cannot destroy a folder another one still needs.

## 3. Two providers for one cloud: azurerm and azapi

A **provider** is the plugin that turns Terraform code into calls to a cloud. Azure has two:

| | `azurerm` | `azapi` |
|---|---|---|
| What it is | Hand-written, one resource type per Azure thing | A thin layer over Azure's own API |
| Reads like | `min_replicas = 0` | The API's own JSON: `body = { properties = { ... } }` |
| Good at | Clear names, defaults, helpful errors | New features, on the day Azure has them |
| Costs you | Waiting until someone adds a feature | You must read the API reference and pick a version |

**The rule here: `azurerm` first, `azapi` only when `azurerm` cannot do it, with a comment saying why.**
It is used three times:

| Resource | Why not `azurerm` |
|---|---|
| Databricks workspace, [`azure/main.tf`](../azure/main.tf) | It cannot make a serverless workspace |
| Container Apps environment, [`ai-gateway-foundation/main.tf`](../ai-gateway-foundation/main.tf) | It has no setting for express mode |
| Container app, [`ai-gateway/main.tf`](../ai-gateway/main.tf) | It works, but never settles. See below |

How to read an `azapi_resource`:

- `type` is the Azure type and the API version, such as `Microsoft.App/containerApps@2026-07-01`.
- `parent_id` is what it lives in, here a resource group.
- `body` is what gets sent.
- `response_export_values` picks what to keep from the answer, such as the app's address.

**A real case.** The container app was first written with `azurerm`. It built without an error, but the next
plan wanted to change it, and so would every plan after that. The provider always sends traffic, cooldown and polling
settings. Express mode accepts them and does not keep them. This is called **drift that never settles**, and it
matters even when the change itself does nothing: once you are used to ignoring a change, you will miss a real one.

There were two ways out. `ignore_changes` would have hidden those settings, right or wrong. Describing the app
with `azapi` sends only what express has, so there is nothing to hide. A `moved` block told Terraform that the
old and new resource are the same app, so it was updated and not rebuilt. The block was removed afterwards: it is only needed once.

**Look at:** `ignore_changes` in that same file. It is right there, because
[a deploy script](../services/ai-gateway/tools/deploy.sh) really does own the image.

**Read:** [when to use which](https://learn.microsoft.com/azure/developer/terraform/provider-selection-azurerm-vs-azapi).

## 4. Signing in without a password

A stored key can leak, and works for whoever has it. This repo stores none. Instead, each caller gets a
short-lived **token**: a signed note saying who it is. The receiver checks the signature and a few **claims**:

| Claim | Question it answers | In this repo |
|---|---|---|
| `iss` | Who signed this? | Entra ID, for this tenant |
| `sub` | Who is it about? | The gateway's identity |
| `aud` | Who is it meant for? | The gateway's audience registration |
| `tid` | Which tenant? | Yours |

How the personal AI gateway reaches Anthropic or OpenAI:

```mermaid
sequenceDiagram
  participant G as Gateway container
  participant E as Azure (Entra ID)
  participant L as Anthropic or OpenAI
  G->>E: Give me a token for my audience
  E-->>G: Token, signed by Entra
  G->>L: Swap this for one of yours
  Note over L: Checks signature, iss, sub, aud, tid<br/>against the rule you typed in
  L-->>G: The lab's own short-lived token
  G->>L: Model request, with that token
  L-->>G: Answer
```

`sub` matters most. A rule that checked only the tenant and the audience would let any identity in the
tenant spend your credit.

**Look at:** [`ai-gateway-foundation/main.tf`](../ai-gateway-foundation/main.tf) makes the identity and the audience.
[The console steps](ai-gateway/CONSOLE-STEPS.md) make the labs trust them. That trust is typed in by hand, which
is why the identity lives in a folder that is never rebuilt.

**Compare:** GitHub signs in to Azure the same way, in [`bootstrap/pipelines.tf`](../bootstrap/pipelines.tf). Find its subject.

## 5. Least privilege

Being signed in says who you are. A **role** or **grant** says what you may do. Give the smallest one, on the smallest thing.

**Look at:** in [`ai-gateway/storage.tf`](../ai-gateway/storage.tf) the gateway's role covers its table, not the
storage account. In [`ai-gateway/databricks.tf`](../ai-gateway/databricks.tf) it may write its trace tables and nothing else in the catalog.

**Look out for:** consoles whose defaults are broad. When the lab rules were made, Anthropic's form started
with the Default workspace and developer access, and OpenAI's with all permissions.

## 6. The Databricks gateway in Terraform

Databricks' Unity Gateway is also just resources. A **provider service** knows how to sign in to Foundry. A
**model service** is the name apps call, with a limit.

**Look at:** [`databricks-gateway/ai_gateway.tf`](../databricks-gateway/ai_gateway.tf) and `gateway.auto.tfvars`
beside it. Once a newer model is deployed in `foundry/`, moving to it is one line here, and no app changes.

## 7. Tests that build nothing

`terraform test` can run with made-up providers. The tests here say what each folder promises: no keys, one
small copy at most, access to its own tables only.

**Try:** in `ai-gateway/`:

```shell
terraform init -backend=false
terraform test
```

Then change `maxReplicas` to 5 in `main.tf`, run the test again, read the failure (its last line is the promise you broke), and undo it. Afterwards
`make plan` connects the folder to its real state again by itself.

## 8. Secrets and state

Terraform normally saves the values it is given in its state, readable by anyone who can open it. Marking one
`sensitive` only hides it on screen. So the rule is that no secret goes through Terraform at all. (Newer versions
have "ephemeral" and "write-only" values that are not saved. This repo does not use them.)

IDs are not secrets. The subscription, tenant and Databricks account IDs are in `settings.json`, because every
folder needs them. The labs' IDs stay in ignored `terraform.tfvars` files, because this repo is public.

## Check yourself

1. Why does `ai-gateway-foundation/` survive `make destroy WHAT=all`?
2. A plan shows `-/+` on a storage account. What happens to the data?
3. Why can a stranger's pull request not reach the cloud?
4. When would you pick `azapi` over `azurerm`?

<details><summary>Answers</summary>

1. The labs trust its identity by object ID. A rebuilt identity has a new one, so the console steps would need redoing.
2. It is deleted with the old account.
3. The checks never sign in, and Azure trusts GitHub only for the approved `gateway` environment.
4. When `azurerm` lacks the feature, or keeps showing changes for settings that do not exist there.

</details>
