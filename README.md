# Databricks Terraform Folder Test

## Start here

Follow the numbered steps in order. The first run creates **one empty folder**
at the root of your Databricks workspace, for example `/terraform-local-test`.
It does not create a cluster, run code, or create Azure resources.

**Important:** Use a test workspace. `terraform apply` changes the workspace;
`terraform destroy` removes the folder managed by this project.

### Terraform words in plain English

- **Resource:** the thing Terraform creates or manages. Here, it is the folder.
- **Plan:** a preview of the change Terraform intends to make.
- **Apply:** make the change shown in the plan.
- **State file:** Terraform's local record of what it manages. Keep it safe and
  run Terraform from the same project folder each time.

## 1. Get the tools

You need access to an Azure Databricks workspace, its workspace URL, Git, and a
browser to sign in.

Choose the instructions for your computer.

### Windows (PowerShell)

Install Terraform and the Databricks CLI:

```powershell
winget install --id Hashicorp.Terraform -e
winget install Databricks.DatabricksCLI
```

Close and reopen PowerShell after installation. Check that both tools work:

```powershell
terraform -version
databricks version
git --version
```

You should see version numbers. Terraform must be version 1.5.0 or newer; the
Databricks CLI must be version 0.205.0 or newer.

### macOS (Terminal)

Install Terraform and the Databricks CLI with Homebrew:

```shell
brew tap hashicorp/tap
brew install hashicorp/tap/terraform
brew install databricks/tap/databricks
```

Check that the tools work:

```shell
terraform -version
databricks version
git --version
```

You should see version numbers. Terraform must be version 1.5.0 or newer; the
Databricks CLI must be version 0.205.0 or newer.

If you do not have Homebrew, install it from [brew.sh](https://brew.sh/).

## 2. Open the project folder

In PowerShell or Terminal, run:

```shell
git clone https://github.com/HuyD0/sample-dbx-tf.git
cd sample-dbx-tf
```

If you already cloned the project, do not clone it again; open a terminal in
that existing `sample-dbx-tf` folder instead.

**Check:** The current folder must be `sample-dbx-tf` before you run Terraform.
You can check with `Get-Location` in PowerShell or `pwd` in Terminal.

## 3. Sign in to your workspace

Ask your Databricks administrator for the **workspace URL**. It looks like
`https://adb-1234567890123456.7.azuredatabricks.net`. Do not use
`https://accounts.azuredatabricks.net`.

Replace `<workspace-url>` with your workspace's host name, then run:

```shell
databricks auth login --host https://<workspace-url>
```

Complete sign-in in the browser. Keep using the same terminal window for the
remaining steps.

Set the workspace host in that terminal:

**Windows PowerShell**

```powershell
$env:DATABRICKS_HOST = "https://<workspace-url>"
```

**macOS Terminal**

```shell
export DATABRICKS_HOST="https://<workspace-url>"
```

**Check:** The following command should print the workspace URL you signed in
to.

Windows:

```powershell
Write-Output $env:DATABRICKS_HOST
```

macOS:

```shell
printf '%s\n' "$DATABRICKS_HOST"
```

If you open a new terminal later, sign in again if needed and set
`DATABRICKS_HOST` again.

## 4. Check the configuration

These checks do not create or change anything in Databricks. They download the
provider Terraform needs.

Run the matching commands from the `sample-dbx-tf` folder.

**Windows PowerShell**

```powershell
.\tests\check-config.ps1
```

**macOS Terminal**

```shell
terraform fmt -check -recursive
terraform init -backend=false -input=false
terraform validate
```

**Check:** The last message should say `Success! The configuration is valid.`
If a command reports an error, stop and use the [troubleshooting](#if-something-goes-wrong)
section before continuing.

`terraform fmt` checks the formatting of Terraform files. The `-check` option
reports formatting problems without editing files; `-recursive` includes
subfolders.

## 5. Preview the change

Initialize Terraform from the project folder:

```shell
terraform init
```

**Check:** Look for `Terraform has been successfully initialized!`

Now preview the change:

```shell
terraform plan
```

For a new folder, the plan should show it will add one resource at
`/terraform-local-test` and should not show unrelated resources to change or
delete.

If the plan says `No changes`, Terraform may already be managing the folder.
Check the output path and Databricks UI before continuing.

If you ran an earlier version of this project, the plan may show the old
personal-home folder being removed and the workspace-root folder being added.
Do not apply unless you have checked the old path and are okay with removing
that old test folder.

**Stop here if the workspace or path is wrong, or if the plan shows changes
you do not understand. Do not apply that plan.** Check
`DATABRICKS_HOST` and ask your administrator if you are unsure.

## 6. Create the folder

Only continue if the plan shows the folder you expect:

```shell
terraform apply
```

Terraform displays the plan again and asks for confirmation. Type `yes` only
if it is the expected folder in the expected workspace. Otherwise, type `no`
or press Ctrl+C.

**Check:** Terraform should report that the apply is complete. It also prints
the folder path. You can print it again with:

```shell
terraform output -raw created_directory_path
```

In the Databricks workspace UI, find the folder at the top level, alongside
folders such as `Users` and `Shared`.

## 7. Remove the test folder when finished

From the same project folder and terminal state, run:

```shell
terraform destroy
```

Review the plan. Type `yes` only if it removes this project's test folder.
This deletes the folder from Databricks.

Do not delete or hand-edit `terraform.tfstate`. Terraform needs this file to
know which folder it manages.

## If something goes wrong

| What you see | What to do |
| --- | --- |
| `terraform` or `databricks` is not recognized | Reopen PowerShell/Terminal and run the version checks in step 1. |
| Sign-in or authentication error | Repeat `databricks auth login` with the workspace URL, then set `DATABRICKS_HOST` in the same terminal. |
| Permission denied creating a folder | Stop. Ask your workspace administrator whether you can create folders at the workspace root. |
| Terraform says the folder already exists but is not in state | Choose a different `directory_name` or ask an administrator for help; do not try to delete or import the folder blindly. |
| The plan shows the wrong workspace or a different folder | Do not apply. Check `DATABRICKS_HOST`, the current project folder, and `directory_name`. |
| `terraform output` or `destroy` cannot find state | Return to the same project folder and computer where you ran `terraform apply`. Do not delete the state file. |

## Optional: run a live smoke test

The script in [`tests/smoke-test.ps1`](./tests/smoke-test.ps1) creates a uniquely
named temporary folder, checks the returned path, and then tries to remove the
folder. It uses a separate temporary state, so it does not change this
project's state.

It still creates a real folder in Databricks. Complete step 3 first, review the
plan, and type `YES` only if you want to proceed.

Windows PowerShell:

```powershell
.\tests\smoke-test.ps1
```

macOS requires PowerShell to run this script. Install it with
`brew install --cask powershell`, then run:

```shell
pwsh -File ./tests/smoke-test.ps1
```

If automatic cleanup fails, the script prints the temporary folder containing
Terraform state. Follow its message and run `terraform destroy` from that
folder.

## Optional: learn how the Terraform files work

Terraform files are instructions that describe what Terraform should create or
manage. In [`main.tf`](./main.tf), this block declares the folder:

```hcl
resource "databricks_directory" "tf_smoke_test" {
  path = "/${var.directory_name}"
}
```

`resource` means Terraform should manage something. Here, `path` is the folder's
location in the Databricks workspace; the leading `/` means the workspace
root, not your computer's disk. The folder name comes from
[`variables.tf`](./variables.tf) and defaults to `terraform-local-test`.

| File | Purpose |
| --- | --- |
| [`main.tf`](./main.tf) | Declares the workspace folder and has a disabled permissions example. |
| [`provider.tf`](./provider.tf) | Connects Terraform to Databricks using the CLI sign-in and `DATABRICKS_HOST`. |
| [`variables.tf`](./variables.tf) | Sets and validates the folder name. |
| [`outputs.tf`](./outputs.tf) | Prints the created folder's full workspace path. |
| [`versions.tf`](./versions.tf) | Sets the minimum Terraform version and Databricks provider version constraint. |
| [`terraform.tfvars.example`](./terraform.tfvars.example) | Example for choosing a different folder name. |
| [`tests/`](./tests/) | Contains the configuration check and live smoke-test scripts. |

Terraform also creates `.terraform/`, `.terraform.lock.hcl`, and
`terraform.tfstate` locally. The state file records resources Terraform
manages. The lock file records the selected provider version. Do not commit the
state file, `.terraform/`, or your local `terraform.tfvars` file.

### Change the folder name

To use a different name, copy the example settings file.

Windows PowerShell:

```powershell
Copy-Item terraform.tfvars.example terraform.tfvars
```

macOS Terminal:

```shell
cp terraform.tfvars.example terraform.tfvars
```

Edit `terraform.tfvars` and set `directory_name` to one folder name without
`/` or `\`. Run `terraform plan` and review it before applying. Changing the
name after creating a folder may cause Terraform to replace the old folder.

### Optional example: grant folder access

The commented-out example in `main.tf` shows how the provider can grant the
signed-in user `CAN_MANAGE` access to the folder. The folder creator already
has this permission, so it is mainly a learning example. Leave it commented
unless you intend to manage folder permissions.

`databricks_permissions` manages permissions authoritatively and can replace
existing permissions on its target. Review the plan and the provider warnings
before enabling it. For collaboration, grant the intended person or group the
least powerful permission they need.

Provider documentation:

- [Databricks Terraform provider](https://registry.terraform.io/providers/databricks/databricks/latest/docs)
- [`databricks_permissions` resource](https://registry.terraform.io/providers/databricks/databricks/latest/docs/resources/permissions)
- [`databricks_current_user` data source](https://registry.terraform.io/providers/databricks/databricks/latest/docs/data-sources/current_user)
- [Databricks folder access-control concepts](https://docs.databricks.com/security/access-control/workspace-acl.html#folder-permissions)

In the provider docs, **Resources** are things Terraform creates or manages.
**Data Sources** look up information about things that already exist. Check
the page's examples, arguments, permissions, and warnings, and compare them
with the provider version selected by `versions.tf` and `.terraform.lock.hcl`.

### Optional example: see configuration drift

Drift is a difference between the configuration Terraform expects and what is
currently in Databricks. Try this only with the empty test folder:

1. Make sure the folder has been created and Terraform state exists.
2. In the Databricks UI, delete the empty test folder.
3. Return to this project folder and run `terraform plan`.

Terraform should notice the missing folder and propose creating it again.
Review the plan; run `terraform apply` to restore the folder, or stop if you
do not want it recreated. Finish with `terraform destroy` if you are done.

Adding files inside the folder may not show drift because this configuration
manages the folder itself, not its contents.
