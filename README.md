# Databricks Terraform Smoke Test

This repository creates **one empty folder** in your Azure Databricks workspace using Terraform.

Use it as a small connectivity test. It does not create a cluster or run any code.

## Before you start

You need:

- [ ] Access to an Azure Databricks workspace
- [ ] Terraform 1.5.0 or newer
- [ ] Databricks CLI
- [ ] A browser for sign-in

Ask your workspace administrator for the **workspace URL**. Use the workspace URL, not `https://accounts.azuredatabricks.net`.

## 1. Install the tools

### macOS

```shell
brew tap hashicorp/tap
brew install hashicorp/tap/terraform
brew tap databricks/tap
brew install databricks
```

### Windows PowerShell

```powershell
winget install --id Hashicorp.Terraform -e
```

Install the Databricks CLI from the [official Databricks guide](https://docs.databricks.com/en/dev-tools/cli/install.html).

### Check both tools

```shell
terraform -version
databricks version
```

If a command is not found, open a new terminal and try again.

## 2. Download this repository

```shell
git clone https://github.com/HuyD0/sample-dbx-tf.git
cd sample-dbx-tf
```

## 3. Sign in

Replace `<workspace-url>` below with your full workspace URL.

```shell
databricks auth login --host https://<workspace-url>
```

Complete sign-in in the browser.

### macOS/Linux

```shell
export DATABRICKS_HOST="https://<workspace-url>"
```

### Windows PowerShell

```powershell
$env:DATABRICKS_HOST="https://<workspace-url>"
```

## 4. Run Terraform

Run these commands **from the repository folder**:

```shell
terraform init
terraform plan
terraform apply
```

For `terraform apply`, type `yes` when prompted.

A folder named `terraform-local-test` will be created under your Databricks user home directory.

You can find it in the Databricks workspace UI under your user home folder.

## 5. Clean up

```shell
terraform destroy
```

Type `yes` when prompted. This removes the folder managed by this repository.

Do not delete or edit `terraform.tfstate` while Terraform is still managing the folder.

## Change the folder name

The default is optional. To change it:

### macOS/Linux

```shell
cp terraform.tfvars.example terraform.tfvars
```

### Windows PowerShell

```powershell
Copy-Item terraform.tfvars.example terraform.tfvars
```

Edit this line in `terraform.tfvars`:

```hcl
directory_name = "your-folder-name"
```

Use one folder name with no `/` or `\` characters.

## Files at a glance

| File | What it does |
| --- | --- |
| `main.tf` | Finds your Databricks home and creates the folder |
| `provider.tf` | Connects Terraform to Databricks using `DATABRICKS_HOST` and CLI sign-in |
| `variables.tf` | Defines the folder-name setting and its default |
| `outputs.tf` | Prints the created folder's full workspace path |
| `terraform.tfvars.example` | Example folder-name override |
| `versions.tf` | Defines required Terraform and provider versions |
| `.gitignore` | Keeps local state and credentials out of Git |

## Troubleshooting

### The workspace URL is wrong

Use a URL like:

```text
https://adb-1234567890123456.7.azuredatabricks.net
```

Do not use `https://accounts.azuredatabricks.net`.

### Sign-in failed

Run the login command again:

```shell
databricks auth login --host https://<workspace-url>
```

Make sure `DATABRICKS_HOST` uses the same workspace URL.

### Permission denied

Ask a workspace administrator whether your user can create workspace directories.

### Command not found

Open a new terminal, then check:

```shell
terraform -version
databricks version
```

### Terraform would change the wrong place

Stop before `terraform apply`. Check:

1. `DATABRICKS_HOST`
2. The workspace shown in `terraform plan`
3. The folder name in `terraform.tfvars`, if used

## Safety

- Use a test workspace.
- Review `terraform plan` before applying.
- Run `terraform destroy` when finished.
- Never commit `terraform.tfstate` or `.tfvars` files.
- Terraform may store sensitive details in local state.
