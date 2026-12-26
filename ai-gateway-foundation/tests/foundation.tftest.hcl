# Offline: both providers are mocked.
mock_provider "azurerm" {
  mock_resource "azurerm_resource_group" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg" }
  }
  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id"
      client_id    = "00000000-0000-4000-8000-000000000021"
      principal_id = "00000000-0000-4000-8000-000000000022"
    }
  }
  mock_resource "azurerm_log_analytics_workspace" {
    defaults = { workspace_id = "00000000-0000-4000-8000-000000000041" }
  }
}
mock_provider "azuread" {
  mock_resource "azuread_application" {
    defaults = { id = "/applications/00000000-0000-4000-8000-000000000030", client_id = "00000000-0000-4000-8000-000000000031" }
  }
}

mock_provider "azapi" {}

variables {
  subscription_id = "00000000-0000-0000-0000-000000000000"
  tenant_id       = "00000000-0000-4000-8000-000000000001"
}

run "names_stay_the_same" {
  assert {
    condition     = azurerm_resource_group.gateway.name == "rg-ai-gateway-dev-eastus2" && azurerm_user_assigned_identity.gateway.name == "id-ai-gateway-dev-eastus2"
    error_message = "These are permanent, so their names carry no random ending."
  }
}

run "the_audience_is_version_2" {
  assert {
    condition     = azuread_application.audience.api[0].requested_access_token_version == 2 && azuread_application_identifier_uri.audience.identifier_uri == "api://00000000-0000-4000-8000-000000000031"
    error_message = "The labs trust version 2 tokens addressed to api://<the audience's client ID>."
  }
  assert {
    condition     = length(azuread_application.audience.password) == 0
    error_message = "The audience must have no secret."
  }
}

run "what_the_labs_are_given" {
  assert {
    condition     = output.issuer_url == "https://login.microsoftonline.com/00000000-0000-4000-8000-000000000001/v2.0" && output.identity_object_id == "00000000-0000-4000-8000-000000000022" && output.audience_client_id == "00000000-0000-4000-8000-000000000031"
    error_message = "The console steps rely on these outputs."
  }
}

run "the_environment_is_kept_here" {
  assert {
    condition     = azapi_resource.environment.body.properties.environmentMode == "Express" && azapi_resource.environment.name == "cae-ai-gateway-dev-eastus2"
    error_message = "The environment must be express and keep its name."
  }
}

run "logs_are_kept_and_stay_free" {
  assert {
    condition     = azapi_resource.environment.body.properties.appLogsConfiguration.logAnalyticsConfiguration.customerId == "00000000-0000-4000-8000-000000000041"
    error_message = "The environment must send its logs to the workspace made here."
  }
  assert {
    condition     = azurerm_log_analytics_workspace.gateway.retention_in_days == 30 && azurerm_log_analytics_workspace.gateway.daily_quota_gb * 31 < 5
    error_message = "Logs are kept 30 days, and a month of them must fit in the 5 GB Azure gives free."
  }
}
