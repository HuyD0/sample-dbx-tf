$ErrorActionPreference = "Stop"

$repositoryRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repositoryRoot

try {
    & terraform fmt -check -recursive
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform formatting check failed."
    }

    & terraform init -backend=false -input=false
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform initialization failed."
    }

    & terraform validate
    if ($LASTEXITCODE -ne 0) {
        throw "Terraform validation failed."
    }

    Write-Host "Terraform configuration checks passed."
}
finally {
    Pop-Location
}
