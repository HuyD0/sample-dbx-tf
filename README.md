# Databricks Terraform local smoke test

This repository is a small starter example for managing an Azure Databricks workspace with Terraform from a developer's local machine. It creates one empty workspace directory under the authenticated user's home directory. It does **not** create a cluster, SQL warehouse, or other compute, so it is suitable as a low-cost connectivity and permissions test.

## What you will create

Terraform will create:

```text
<your Databricks home>/terraform-local-test
```

The directory is managed by Terraform. Run `terraform destroy` when you are finished to remove this test resource. Use a dedicated test workspace and do not place valuable content in this directory.

## Prerequisites

Ask your team/workspace administrator for the correct **workspace URL** and verify that your account has permission to create workspace directories. You will need:

- An Azure Databricks workspace you can reach from your machine.
- The [Terraform CLI](https://developer.hashicorp.com/terraform/install) installed and available on your `PATH`.
- The [Databricks CLI](https://docs.databricks.com/en/dev-tools/cli/install.html) installed and available on your `PATH`.
- A browser for the OAuth sign-in flow.

Use a workspace URL like `https://adb-1234567890123456.7.azuredatabricks.net`. Do not use the account console URL (`https://accounts.azuredatabricks.net`) for this workspace-level example.

## 1. Get the code

Clone this repository and open its directory in a terminal:

```shell
git clone https://github.com/HuyD0/sample-dbx-tf.git
cd sample-dbx-tf
```

## 2. Authenticate with Databricks

User OAuth through the Databricks CLI is recommended for local development; this example does not require a personal access token.

Sign in to the workspace (replace the URL with your workspace URL):

```shell
databricks auth login --host https://<your-workspace-url>
```

Complete the browser sign-in prompt using your Azure Databricks user account. Then set `DATABRICKS_HOST` in the same terminal session.

**macOS/Linux (Bash or similar):**

```shell
export DATABRICKS_HOST="https://<your-workspace-url>"
```

**Windows PowerShell:**

```powershell
$env:DATABRICKS_HOST="https://<your-workspace-url>"
```

For example, if your workspace URL is `https://adb-1234567890123456.7.azuredatabricks.net`, use that full URL in both commands. The environment variable is temporary and applies only to the current shell window.

## 3. Initialize and review the plan

From the repository directory, initialize Terraform and review the proposed change:

```shell
terraform init
terraform plan
```

Confirm the plan targets the expected workspace and only creates the test directory before continuing. Terraform will use the host from `DATABRICKS_HOST` and your local Databricks CLI OAuth session.

## 4. Apply and verify

Create the directory:

```shell
terraform apply
```

Type `yes` when prompted. Terraform prints the `created_directory_path` output. You can also verify the directory in the Databricks workspace UI under your user home directory.

## 5. Clean up

When you have finished testing, remove the directory managed by this configuration:

```shell
terraform destroy
```

Review the destroy plan and type `yes` to confirm. Do not remove or edit the local Terraform state file while resources are still managed by this configuration; Terraform uses it to track what it created.

## Common issues

- **Wrong URL:** `DATABRICKS_HOST` must be your workspace URL, not the Databricks account console URL.
- **OAuth or profile error:** Run `databricks auth login --host https://<your-workspace-url>` again, confirm the browser login succeeds, and ensure the same workspace URL is set in `DATABRICKS_HOST`.
- **Permission error:** Ask a workspace administrator to confirm that your user can create directories in the workspace.
- **Network error:** If the workspace restricts public access or uses Private Link/VNet restrictions, run from an approved network, VPN, or reachable self-hosted machine.
- **Unexpected target:** Stop before applying. Check the `DATABRICKS_HOST` value and the workspace URL shown by the plan.

## Terraform files and state

- `main.tf` contains the provider configuration, current-user lookup, directory resource, and output.
- `terraform.tfstate` and `.terraform/` are local working files and should not be committed. The included `.gitignore` excludes them.

This is a minimal local smoke test, not a production Terraform layout. For shared or production deployments, follow your team's conventions for remote state, access controls, review, and workspace-specific configuration.
