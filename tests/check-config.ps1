# Offline checks: formatting, validation and the mocked tests in
# tests/*.tftest.hcl. Nothing is created or changed in Databricks.
#
# Run from the project folder:
#   powershell -ExecutionPolicy Bypass -File .\tests\check-config.ps1

$ErrorActionPreference = "Stop"

$repositoryRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repositoryRoot

try {
    if (-not (Get-Command terraform -ErrorAction SilentlyContinue)) {
        throw "Terraform was not found. Install Terraform and reopen PowerShell."
    }

    & terraform fmt -check -recursive
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform formatting check failed. Run 'terraform fmt -recursive' to fix the files listed above."
    }

    & terraform init -backend=false -input=false
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform initialization failed."
    }

    & terraform validate
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform validation failed."
    }

    & terraform test
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform tests failed."
    }

    Write-Host "Terraform configuration checks passed."
}
finally {
    Pop-Location
}
