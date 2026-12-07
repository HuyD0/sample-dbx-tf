$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($env:DATABRICKS_HOST)) {
    throw "Set DATABRICKS_HOST and sign in with 'databricks auth login' before running this test."
}

if (-not (Get-Command terraform -ErrorAction SilentlyContinue)) {
    throw "Terraform was not found. Install Terraform and reopen PowerShell."
}

$repositoryRoot = Split-Path -Parent $PSScriptRoot
$testRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("databricks-terraform-smoke-" + [guid]::NewGuid().ToString("N"))
$directoryName = "terraform-smoke-test-" + [guid]::NewGuid().ToString("N")
$applyAttempted = $false
$cleanupSucceeded = $true

New-Item -ItemType Directory -Path $testRoot | Out-Null
Get-ChildItem -Path $repositoryRoot -Filter "*.tf" -File | Copy-Item -Destination $testRoot
Push-Location $testRoot

try {
    & terraform init -input=false
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform initialization failed."
    }

    & terraform plan -input=false -var "directory_name=$directoryName"
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform plan failed."
    }

    $confirmation = Read-Host "Review the plan above. Type YES to create the temporary folder in $env:DATABRICKS_HOST"
    if ($confirmation -cne "YES") {
        throw "Smoke test cancelled; no Databricks resources were created."
    }

    $applyAttempted = $true
    & terraform apply -auto-approve -input=false -var "directory_name=$directoryName"
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform apply failed."
    }

    $createdPath = & terraform output -raw created_directory_path
    if ($LASTEXITCODE -ne 0) {
        throw "Could not read the created directory path from Terraform output."
    }

    $createdPath = $createdPath.Trim()
    if (-not $createdPath.EndsWith("/$directoryName", [System.StringComparison]::Ordinal)) {
        throw "Unexpected directory path returned by Terraform: $createdPath"
    }

    Write-Host "Smoke test passed. Created directory: $createdPath"
}
finally {
    if ($applyAttempted) {
        & terraform destroy -auto-approve -input=false -var "directory_name=$directoryName"
        if ($LASTEXITCODE -ne 0) {
            $cleanupSucceeded = $false
            Write-Warning "Automatic cleanup failed. Terraform state was kept at $testRoot. Run 'terraform destroy' from that folder."
        }
    }

    Pop-Location

    if ($cleanupSucceeded) {
        Remove-Item -Path $testRoot -Recurse -Force
    }
}
