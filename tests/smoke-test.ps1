# Live smoke test: creates a uniquely named temporary folder in Databricks,
# checks that it exists, then removes it and checks that it is gone.
# It uses its own temporary Terraform state, so this project's state is not
# changed.
#
# Run from the project folder:
#   powershell -ExecutionPolicy Bypass -File .\tests\smoke-test.ps1
#   powershell -ExecutionPolicy Bypass -File .\tests\smoke-test.ps1 -DatabricksProfile my-profile

param(
    [string]$DatabricksProfile = "sample-dbx-tf"
)

$ErrorActionPreference = "Stop"

function Test-WorkspacePath {
    param([string]$Path)

    # Native commands write errors to stderr; in Windows PowerShell 5.1 that
    # stops the script when $ErrorActionPreference is "Stop" and stderr is
    # redirected, so relax it just for this call.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & databricks workspace get-status $Path --profile $DatabricksProfile 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
}

foreach ($tool in @("terraform", "databricks")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "$tool was not found. Install it (README step 1) and reopen PowerShell."
    }
}

$currentUserJson = & databricks current-user me --profile $DatabricksProfile
if ($LASTEXITCODE -ne 0) {
    throw "Could not sign in with Databricks CLI profile '$DatabricksProfile'. Run README step 3, then try again."
}
$currentUser = ($currentUserJson | Out-String) | ConvertFrom-Json
Write-Host "Signed in as $($currentUser.userName) using profile '$DatabricksProfile'."

$repositoryRoot = Split-Path -Parent $PSScriptRoot
$testRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("databricks-terraform-smoke-" + [guid]::NewGuid().ToString("N"))
$directoryName = "terraform-smoke-test-" + [guid]::NewGuid().ToString("N")
$expectedPath = "/$directoryName"
$terraformVars = @("-var", "directory_name=$directoryName", "-var", "databricks_profile=$DatabricksProfile")
$applyAttempted = $false
$cleanupSucceeded = $true

New-Item -ItemType Directory -Path $testRoot | Out-Null
Get-ChildItem -Path $repositoryRoot -Filter "*.tf" -File | Copy-Item -Destination $testRoot
Copy-Item -Path (Join-Path $repositoryRoot ".terraform.lock.hcl") -Destination $testRoot
Push-Location $testRoot

try {
    & terraform init -input=false
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform initialization failed."
    }

    & terraform plan -input=false -out=tfplan @terraformVars
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform plan failed."
    }

    $confirmation = Read-Host "Review the plan above. Type YES to create the temporary folder $expectedPath as $($currentUser.userName)"
    if ($confirmation -cne "YES") {
        throw "Smoke test cancelled; no Databricks resources were created."
    }

    $applyAttempted = $true
    & terraform apply -input=false tfplan
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform apply failed."
    }

    $createdPath = & terraform output -raw created_directory_path
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read the created directory path from Terraform output."
    }

    $createdPath = ($createdPath | Out-String).Trim()
    if ($createdPath -cne $expectedPath) {
        throw "Unexpected directory path returned by Terraform: $createdPath (expected $expectedPath)"
    }

    if (-not (Test-WorkspacePath $expectedPath)) {
        throw "Terraform reported success, but $expectedPath was not found in the workspace."
    }

    Write-Host "Folder exists in the workspace: $expectedPath"
}
finally {
    if ($applyAttempted) {
        & terraform destroy -auto-approve -input=false @terraformVars
        if ($LASTEXITCODE -ne 0) {
            $cleanupSucceeded = $false
            Write-Warning "Automatic cleanup failed. Terraform state was kept at $testRoot. Run 'terraform destroy' from that folder."
        }
        elseif (Test-WorkspacePath $expectedPath) {
            $cleanupSucceeded = $false
            Write-Warning "Terraform destroy finished, but $expectedPath still exists. Delete it in the Databricks UI. Terraform state was kept at $testRoot."
        }
    }

    Pop-Location

    if ($cleanupSucceeded) {
        Remove-Item -Path $testRoot -Recurse -Force
    }
}

if ($cleanupSucceeded) {
    Write-Host "Smoke test passed. The temporary folder was created, found and removed."
}
