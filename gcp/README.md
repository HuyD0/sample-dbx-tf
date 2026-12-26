# GCP foundation

Builds everything needed to call Gemini from Azure with no stored key, and removes it again:
the Google project, its budget, a spending cap on model calls, and the sign-in link.
It can also let app repos deploy to GCP. Apply it by hand, not in CI.
**It has not been applied to a real account yet.**

| Part | Setting | Default |
|---|---|---|
| A new Google project with the AI service on | `billing_account` | Required |
| Email at 50%, 90% and 100% of a monthly budget | `monthly_budget` | 20 |
| Pause model calls at a monthly limit | `gemini_monthly_cap` | 15 |
| Azure apps calling Gemini | `azure_workloads` | Off |
| Other Google services | `extra_apis` | Off |
| App repos deploying from GitHub | `apps` | Off |

The setup is free. Model calls and deployed apps cost money.

## Once, before the first build

Two things cannot be made by Terraform: your Google account and its billing account. Then:

```shell
brew install --cask gcloud-cli
gcloud auth application-default login     # Google, for Terraform
gcloud auth login                         # Google, for the gcloud command below
az login                                  # Azure: the state and the sign-in link
gcloud billing accounts list              # the ID for terraform.tfvars
```

You need to be an administrator of the billing account. It must be bought from Google directly;
spend caps do not work on reseller accounts.

## Build

```shell
cd gcp
cp terraform.tfvars.example terraform.tfvars    # then fill it in
terraform init -backend-config=../backend.json
terraform plan -out=tfplan
terraform apply tfplan
```

Or, from the top folder: `make deploy WHAT=gcp`. State is kept in Azure, so it outlives the Google project.

If `azure_workloads` names an identity, that identity must exist first:
`make deploy WHAT="ai-gateway-foundation gcp"`.

If Google refuses to create the project, which can happen on a personal account with no
organization, create one in the console and set `existing_project_id`. The rest works the same.

## Destroy and rebuild

```shell
make destroy WHAT=gcp      # from the top folder
make deploy WHAT=gcp
```

- **The project ID changes every time.** Google never lets a deleted ID be used again. Apps read
  the new values from `terraform output gemini`.
- **Destroy deletes the whole project** and anything in it, including apps deployed there.
  Destroy those from their own repos first. With `existing_project_id`, the project itself stays.
- **Google keeps a deleted project for 30 days,** and it counts towards how many you may have.
  Many rebuilds in one month can hit that limit.
- **A rebuild starts the budget and the cap again from zero,** because it is a new project.

## Spending limits

- The **budget** covers the whole project and only sends email.
- The **cap** covers model calls. Google pauses them for the rest of the month. It is not instant
  and you pay for any overshoot, so keep it under your real limit. It ignores credits.
- No Azure app is allowed to call a model until the cap exists.
- The Google provider cannot set a cap yet, so Terraform runs `scripts/spend_cap.py`. It will not
  notice a cap you change by hand in the console. To put it back:
  `terraform apply -replace=terraform_data.gemini_spend_cap`
- To allow more calls after the cap is reached, raise `gemini_monthly_cap` and apply.

## Let an Azure app call Gemini

1. Create the app's managed identity first, then add its name to `azure_workloads` and apply.
   If you rebuild the identity later, apply again: it is looked up by name.
2. In the app, request an Azure token for `token_scope` from `terraform output gemini`, and
   exchange it with Google using `provider` and the app's service account.
   If sign-in is refused, decode the token: its issuer must end in `/v2.0`.

The app can call models and nothing else. Google's newer Interactions API needs more; for that,
add `roles/aiplatform.user` to the workload's `roles`.

This links identities, not networks. Traffic goes over HTTPS on the public internet.

## Models and locations

Checked on 25 December 2026. Look again before relying on it:
[locations](https://docs.cloud.google.com/gemini-enterprise-agent-platform/resources/locations),
[prices](https://cloud.google.com/vertex-ai/generative-ai/pricing).

- Google now calls Vertex AI "Gemini Enterprise Agent Platform". The API name has not changed.
- **Toronto does not serve Gemini. Montreal (`northamerica-northeast1`) does**, with
  `gemini-3.8-flash` and `gemini-3.5-flash`, and costs 10% more than `global`.
- `global` has every main model, but a request may be processed in any country.
- The app picks the location on each call. `region` here does not.

## Connect an app repo (optional)

Each app in `apps` gets three service accounts:

| Account | Used by | Can do |
|---|---|---|
| `<app>-deploy` | The app's pipeline, on `main` only | Manage Cloud Run, Artifact Registry and secrets; write the app's own state |
| `<app>-plan` | The app's pipeline, on pull requests | Read only |
| `<app>-run` | The app itself | Nothing until the app repo grants it something |

**Apps in one project are not isolated from each other.** The deploy roles cover the whole
project, so one app's pipeline can change another's services, read its secret values, replace
its images and run its Cloud Run jobs.

Save the values from `terraform output` as variables, not secrets, in the app repo. Do it again
after a rebuild:

```shell
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER -R OWNER/REPO --body "<workload_identity_provider>"
gh variable set GCP_SERVICE_ACCOUNT            -R OWNER/REPO --body "<deploy_service_account>"
gh variable set GCP_PLAN_SERVICE_ACCOUNT       -R OWNER/REPO --body "<plan_service_account>"
```

In the app's `infra/`:

- Store state in the `state_bucket` and `state_prefix` shown for the app. That bucket is in
  Google, so app pipelines need no Azure sign-in. It is deleted with the project.
- Run the Cloud Run service as `<app>-run`. The pipeline cannot deploy as any other account.
- On pull requests, sign in with the plan account and run `terraform plan -lock=false`.
- For a bucket, grant access on that bucket. The role lists here leave storage out on purpose:
  a project-wide storage role would open every app's state.

If the app calls Azure, set `calls_azure = true` and give its `azure_object_id` a role on the
Azure resource. In the app, get an ID token with the audience `api://AzureADTokenExchange` and
use it as the client assertion when signing in to Azure as `azure_client_id`.
