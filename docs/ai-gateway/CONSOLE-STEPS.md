# Console steps for the personal AI gateway

Two things Terraform cannot do: tell Anthropic and tell OpenAI to trust the gateway's Azure
identity. Do them once, after `ai-gateway-foundation/` is built and before `ai-gateway/`.

They need redoing only if `ai-gateway-foundation/` is ever destroyed, because a new identity gets a
new object ID.

## Before you start

```shell
make deploy WHAT=ai-gateway-foundation
terraform -chdir=ai-gateway-foundation output
```

Keep that output open. The steps below use these five values by name:

| Output | What it is |
|---|---|
| `issuer_url` | Who signs the gateway's token |
| `identity_object_id` | The gateway itself. Labs call this the subject |
| `tenant_id` | Your Entra tenant |
| `audience_client_id` | Who the token is addressed to |
| `identity_client_id` | Not typed into a console. Listed so you do not confuse it with the object ID |

**The one rule:** every rule or mapping must pin the subject. One that checks only the tenant and
the audience would let any identity in your tenant spend your credit.

Do not copy any of these values, or the IDs the consoles give back, into a tracked file.

**If you did these steps before for an earlier identity:** the old rule and mapping trust the old
identity, not this one. At Anthropic, reuse the existing issuer if its address equals `issuer_url`, and
add a new rule. At OpenAI, add a new provider and mapping, because the old provider carries the old
audience. Once a call through the new gateway works at each lab, archive the old Anthropic rule, delete
the old OpenAI mapping and provider, and delete the old identity and its audience registration in Azure.

## Anthropic Console

1. **Workspace.** Under settings, create or pick one workspace for the gateway. Under spending, give
   it a monthly limit.
2. **Federation issuer.** Federation is under API keys. Add an issuer that uses OIDC discovery:
   - Issuer address: `issuer_url`
   - Maximum token lifetime: 25 hours. Azure's token lasts a little over 24.
3. **Service account.** Create one and make it a member of the gateway's workspace. It is always a
   member of the Default workspace too; that cannot be unticked.
4. **Rule.** Create a rule on that issuer for that service account:
   - Subject: `identity_object_id`
   - Tenant claim (`tid`): `tenant_id`
   - Audience: `audience_client_id`, as the bare ID, without `api://` in front
   - Workspace: the gateway's one
   - Scope: `workspace:inference` only. The picker takes one scope; choosing a second replaces the first.
   - Token lifetime: 10 minutes

   Check the workspace, the scope and the lifetime before you save: the form starts with the Default workspace,
   `workspace:developer` and one hour.
5. Note four IDs: the organization, the workspace, the service account and the rule.

Archiving an issuer, a rule or a service account cannot be undone.

## OpenAI

1. **Project.** Create or pick one project for the gateway and give it a monthly spend limit. The limit
   lags by several minutes and can be overshot, so set it below what you can accept.
2. **Workload identity provider.** At organization level, add one:
   - Issuer: `issuer_url`
   - Audience: `audience_client_id`, as the bare ID
3. **Service account.** Create one in the gateway's project, limited to model requests.
4. **Mapping.** Map the provider to that service account:
   - Subject: `identity_object_id`
   - Tenant: `tenant_id`
   - Permissions: Restricted, with "Model capabilities" set to Request and everything else to None

   The form starts with all permissions and with making a new service account. Change both.
5. Note two IDs: the identity provider and the service account. The service account's ID is not
   shown on the project's members page; read it from the mapping's edit dialog.

## Then

Put the IDs in `ai-gateway/terraform.tfvars`, which Git ignores:

| Setting | From |
|---|---|
| `anthropic.organization_id`, `workspace_id`, `service_account_id`, `federation_rule_id` | Anthropic, step 5 |
| `openai.identity_provider_id`, `service_account_id` | OpenAI, step 5 |
| `openai.model` | OpenAI's pricing page, for the test call |

The Claude model is in [`ai-gateway/models.auto.tfvars`](../../ai-gateway/models.auto.tfvars), which is committed.

```shell
make deploy WHAT=ai-gateway
```

## Check it worked

Call the gateway once for each lab. If a lab refuses the sign-in, decode the Azure token and compare
it with the rule: the issuer must end in `/v2.0`, `sub` must be `identity_object_id`, `tid` must be
`tenant_id`, and `aud` must be `audience_client_id` without `api://`.
