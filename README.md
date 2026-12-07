# Databricks Terraform local smoke test

This repository is a small starter example for managing an Azure Databricks workspace with Terraform from a developer's local machine. It creates one empty workspace directory under the authenticated user's home directory. It does **not** create a cluster, SQL warehouse, or other compute, so it is a low-cost connectivity and permissions test.

## What the smoke test checks

A smoke test is a minimal end-to-end check that confirms the key parts work together. Terraform initializes the Databricks provider, authenticates to the workspace, looks up the signed-in user's home path, and creates a single empty workspace directory. A successful plan and apply show that the workspace URL, local credentials, network connection, and directory permissions are working. It does not test compute provisioning and creates no compute resources.

The default directory is:

```text
<your Databricks home>/terraform-local-test
```

Terraform manages this resource. Run `terraform destroy` when finished. Use a test workspace and do not put valuable content in the directory.

## Why the Terraform files are at the repository root

This repository is currently one complete, minimal example. Keeping its `.tf` files at the root means you can clone the repository and run Terraform commands without changing directories. Terraform does not require this layout: a larger repository with several independent examples could place this configuration in a directory such as `examples/local-smoke-test/` and run Terraform there.

## Prerequisites

Ask your team/workspace administrator for the correct **workspace URL** and verify your account can create workspace directories. You will need:

- An Azure Databricks workspace reachable from your machine.
- Terraform CLI 1.5.0 or later.
- Databricks CLI.
- A browser for OAuth sign-in.

Use a workspace URL like `https://adb-1234567890123456.7.azuredatabricks.net`. Do not use the account console URL (`https://accounts.azuredatabricks.net`) for this workspace-level example.

## Install Terraform and Databricks CLIs

Use the official installation docs if your operating system or package manager differs from the examples below:

- [Install Terraform](https://developer.hashicorp.com/terraform/install)
- [Install the Databricks CLI](https://docs.databricks.com/en/dev-tools/cli/install.html)

### Windows PowerShell

Install Terraform using Windows Package Manager (winget):

```powershell
winget install --id Hashicorp.Terraform -e
```

Install the Databricks CLI using the current Windows instructions in the [Databricks CLI installation guide](https://docs.databricks.com/en/dev-tools/cli/install.html). Installation methods can change, so use that guide if winget is unavailable or the package cannot be found.

Open a new PowerShell window, then verify both commands are on your `PATH`:

```powershell
terraform -version
databricks version
```

### macOS

With [Homebrew](https://brew.sh/) installed:

```shell
brew tap hashicorp/tap
brew install hashicorp/tap/terraform
brew tap databricks/tap
brew install databricks
```

Verify the installations:

```shell
terraform -version
databricks version
```

### Linux

Follow the official [Terraform installation instructions](https://developer.hashicorp.com/terraform/install) and [Databricks CLI installation instructions](https://docs.databricks.com/en/dev-tools/cli/install.html) for your distribution and CPU architecture. Then verify:

```shell
terraform -version
databricks version
```

If a command is not found, confirm the installation succeeded, open a new terminal, and check that its install directory is on your `PATH`.

## 1. Get the code

Clone this repository and open its directory in a terminal:

```shell
git clone https://github.com/HuyD0/sample-dbx-tf.git
cd sample-dbx-tf
```

## 2. Authenticate with Databricks

User OAuth through the Databricks CLI is recommended for local development; this example does not require a personal access token. Sign in to the workspace (replace the URL with your workspace URL):

```shell
databricks auth login --host https://<your-workspace-url>
```

Complete the browser sign-in prompt using your Azure Databricks user account. Set `DATABRICKS_HOST` in the same terminal session.

**macOS/Linux (Bash or similar):**

```shell
export DATABRICKS_HOST="https://<your-workspace-url>"
```

**Windows PowerShell:**

```powershell
$env:DATABRICKS_HOST="https://<your-workspace-url>"
```

Use the same full workspace URL in both commands. The environment variable applies only to the current shell window.

## 3. Configure and run Terraform

The default directory name is `terraform-local-test`; you can use it without creating any additional configuration. To customize it, copy the example variable file and edit it:

**macOS/Linux:**

```shell
cp terraform.tfvars.example terraform.tfvars
```

**Windows PowerShell:**

```powershell
Copy-Item terraform.tfvars.example terraform.tfvars
```

Set `directory_name` in `terraform.tfvars` to a different single folder name if desired. This variable controls only the child directory name; Terraform always creates it under the authenticated user's home. The local `terraform.tfvars` file is ignored by Git.

Initialize the provider and review the plan:

```shell
terraform init
terraform plan
```

Confirm the plan targets the expected workspace and creates only the test directory. Then apply:

```shell
terraform apply
```

Type `yes` when prompted. Terraform prints the `created_directory_path` output. You can also verify the directory in the Databricks workspace UI under your user home directory.

## 4. Clean up

When you have finished testing, remove the directory managed by this configuration:

```shell
terraform destroy
```

Review the destroy plan and type `yes` to confirm. Terraform uses its state file to track managed resources; do not delete or edit the state while resources are still managed by this configuration.

## Terraform file guide

Terraform loads all `.tf` files in the current directory as one configuration; splitting them by purpose is a readability convention, not a requirement.

| File | Purpose |
| --- | --- |
| `versions.tf` | Declares the minimum Terraform version and the Databricks provider source and version constraint. `terraform init` downloads the provider. |
| `provider.tf` | Configures the Databricks provider. It intentionally has no hard-coded credentials; the provider reads `DATABRICKS_HOST` and uses the local Databricks CLI OAuth credentials. |
| `variables.tf` | Declares `directory_name`, its default, description, type, and validation. Variables let you customize configuration without editing resource logic. |
| `main.tf` | Contains the current-user data lookup and the directory resource. Data sources read existing information; resources create and manage infrastructure. |
| `outputs.tf` | Exposes `created_directory_path` after apply so you can see the full workspace path. |
| `terraform.tfvars.example` | Example local value for `directory_name`; copy it to `terraform.tfvars` to override the default. |
| `.gitignore` | Excludes local state, downloaded providers, and local variable files. |

Terraform state can contain sensitive infrastructure details. This example uses local state for simplicity; do not commit `terraform.tfstate`. For shared or production deployments, follow your team's conventions for remote state, access controls, and review. A generated `.terraform.lock.hcl` is intentionally **not** ignored; review and commit it to keep provider selections reproducible.

## Common issues

- **Wrong URL:** `DATABRICKS_HOST` must be your workspace URL, not the Databricks account console URL.
- **OAuth or profile error:** Run `databricks auth login --host https://<your-workspace-url>` again, confirm browser sign-in succeeds, and ensure the same workspace URL is set in `DATABRICKS_HOST`.
- **Permission error:** Ask a workspace administrator to confirm that your user can create directories in the workspace.
- **Network error:** If the workspace restricts public access or uses Private Link/VNet restrictions, run from an approved network, VPN, or reachable self-hosted machine.
- **Unexpected target:** Stop before applying. Check `DATABRICKS_HOST` and the workspace URL shown by the plan.
- **CLI command not found:** Open a new terminal and verify the CLI install directory is on your `PATH`.
