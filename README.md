# Databricks Terraform Smoke Test

This repository creates **one empty folder** in your Azure Databricks workspace using Terraform.

Use it as a small connectivity test. It does not create a cluster or run any code.

## What the Terraform code means

Terraform files are instructions describing what Terraform should look up and
what it should create or manage. You do not need to know Terraform to run this
project. The main file declares one important building block:

- **`resource` means “create and manage something.”** Here, Terraform creates
  one empty folder at the root of the Databricks workspace (not on your
  computer). Terraform remembers the folder so it can report changes or remove
  it later.

This is the code in `main.tf`:

```hcl
resource "databricks_directory" "tf_smoke_test" {
  path = "/${var.directory_name}"
}
```

In plain language, this tells Terraform to create and manage an empty folder
directly under the Databricks workspace root. The `/` at the start means the
workspace root; it is not a folder on your computer. The folder name defaults
to `terraform-local-test`; you can change it as described below.

## Before you start

You need:

- [ ] Access to an Azure Databricks workspace
- [ ] Terraform 1.5.0 or newer
- [ ] Databricks CLI
- [ ] A browser for sign-in

Ask your workspace administrator for the **workspace URL**. Use the workspace URL, not `https://accounts.azuredatabricks.net`.

## 1. Install the tools

### Windows PowerShell

```powershell
winget install --id Hashicorp.Terraform -e
```

Install the Databricks CLI using the [official Windows installation instructions](https://docs.databricks.com/en/dev-tools/cli/install.html).

If Terraform or the Databricks CLI is not found after installation, close and reopen
PowerShell or VS Code so the terminal can load the updated `PATH`.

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

On Windows, run the commands above in PowerShell. You can also open the cloned
folder in VS Code and use its integrated PowerShell terminal.

## 3. Sign in

Replace `<workspace-url>` below with your full workspace URL.

```shell
databricks auth login --host https://<workspace-url>
```

Complete sign-in in the browser.

### Windows PowerShell

```powershell
$env:DATABRICKS_HOST="https://<workspace-url>"
```

This environment variable is only set in the current PowerShell session. Repeat
the command in a new terminal before running Terraform.

## 4. Run Terraform

Run these commands **from the repository folder**. In PowerShell, confirm that
the folder name in the prompt is `sample-dbx-tf` before continuing.

```shell
terraform init
terraform plan
terraform apply
```

For `terraform apply`, type `yes` when prompted.

A folder named `terraform-local-test` will be created at the root of your Databricks workspace.

You can find it in the Databricks workspace UI at the top level, alongside folders such as `Users` and `Shared`.

After the command succeeds, the folder path is also printed by the
`created_directory_path` output.

## Test examples

The runnable test scripts are in the [`tests/`](./tests/) folder.

### Check the Terraform files without changing Databricks

From the repository folder in PowerShell, run:

```powershell
.\tests\check-config.ps1
```

This script checks formatting, initializes Terraform without a remote backend,
and validates the configuration. It does not create or change anything in
Databricks. It does download the required Terraform provider.

`terraform fmt` is Terraform's formatter: it standardizes whitespace and
indentation in `.tf` files without changing their behavior. The script runs it
with `-check`, so it reports formatting issues without editing files, and
`-recursive`, so it also checks subfolders.

### Test against a Databricks workspace

This test creates a uniquely named temporary folder at the workspace root,
checks the path returned by Terraform, and then tries to remove the folder. It
uses a separate temporary Terraform state so it does not change the state for
your regular project run.

First, complete the sign-in and set `DATABRICKS_HOST` as described above. Then
run:

```powershell
.\tests\smoke-test.ps1
```

Review the plan and type `YES` when prompted to allow the test to create the
folder. The script automatically runs `terraform destroy` afterward. If
automatic cleanup fails, it keeps the temporary Terraform files and prints
their location so you can run `terraform destroy` manually.

## 5. Clean up

```shell
terraform destroy
```

Type `yes` when prompted. This removes the folder managed by this repository.

Do not delete or edit `terraform.tfstate` while Terraform is still managing the folder.

## Change the folder name

The default is optional. To change it:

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
| `main.tf` | Declares the empty folder to manage at the Databricks workspace root |
| `provider.tf` | Configures the Databricks Terraform provider using `DATABRICKS_HOST` and local Databricks CLI OAuth credentials |
| `variables.tf` | Defines `directory_name`, its default of `terraform-local-test`, and validation rules |
| `outputs.tf` | Returns the full workspace path of the created folder |
| `terraform.tfvars.example` | Shows how to override the folder name locally |
| `versions.tf` | Requires Terraform 1.5 or newer and pins the Databricks provider to the compatible `~> 1.59` line |
| `.gitignore` | Prevents Terraform state, the `.terraform` directory, and local variable files from being committed |
| `tests/check-config.ps1` | Runs local formatting and configuration checks without changing Databricks |
| `tests/smoke-test.ps1` | Creates a temporary Databricks folder, verifies its path, and attempts to clean it up |
| `README.md` | Provides setup, usage, customization, cleanup, and troubleshooting instructions |

Terraform also creates local files and directories when commands are run:

| Local item | What it does |
| --- | --- |
| `.terraform/` | Contains downloaded providers and Terraform initialization data |
| `.terraform.lock.hcl` | Records the exact provider versions selected during initialization |
| `terraform.tfstate` | Tracks the folder Terraform manages, including its workspace path |
| `terraform.tfvars` | Optional local folder-name override created from `terraform.tfvars.example` |

Do not commit `terraform.tfstate`, `terraform.tfvars`, or `.terraform/`. The
current `.gitignore` already excludes these local files.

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
