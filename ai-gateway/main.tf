# The personal AI gateway: one small container that calls Anthropic, OpenAI and Foundry and writes
# traces to Databricks, all as the identity from ai-gateway-foundation/. It stores no keys.
# Everything here can be destroyed and built again. Who the gateway is stays in the foundation.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  backend  = jsondecode(file("${path.module}/../backend.json"))

  foundation = data.terraform_remote_state.foundation.outputs
  azure      = data.terraform_remote_state.azure.outputs
  platform   = data.terraform_remote_state.databricks.outputs
  admins     = data.terraform_remote_state.bootstrap.outputs.admins_group

  workload = "ai-gateway"
  name     = "${local.workload}-${local.settings.environment}-${local.settings.location}"
  tags     = merge(local.settings.tags, { workload = local.workload, env = local.settings.environment })

  resource_group_id = "/subscriptions/${var.subscription_id}/resourceGroups/${local.foundation.resource_group_name}"

  audience = "api://${local.foundation.audience_client_id}"

  # Foundry is connected only while a chosen model is in it.
  uses_foundry = anytrue([for model in concat([var.models.default], values(var.models.by_feature)) : startswith(model, "foundry/")])
  foundry      = one(data.terraform_remote_state.foundry[*].outputs)

  # Exactly what the service reads. Lab IDs are not secrets, but they stay out of this public repo.
  environment = merge({
    AZURE_CLIENT_ID                 = local.foundation.identity_client_id
    ANTHROPIC_WIF_AUDIENCE          = local.audience
    ANTHROPIC_FEDERATION_RULE_ID    = var.anthropic.federation_rule_id
    ANTHROPIC_ORGANIZATION_ID       = var.anthropic.organization_id
    ANTHROPIC_SERVICE_ACCOUNT_ID    = var.anthropic.service_account_id
    ANTHROPIC_WORKSPACE_ID          = var.anthropic.workspace_id
    ANTHROPIC_MODEL                 = var.models.default
    OPENAI_WIF_AUDIENCE             = local.audience
    OPENAI_IDENTITY_PROVIDER_ID     = var.openai.identity_provider_id
    OPENAI_SERVICE_ACCOUNT_ID       = var.openai.service_account_id
    OPENAI_MODEL                    = var.openai.model
    DATABRICKS_HOST                 = local.platform.workspace_host
    DATABRICKS_TRACE_EXPERIMENT_ID  = databricks_mlflow_experiment.traces[var.trace_app].id
    MLFLOW_TRACING_SQL_WAREHOUSE_ID = local.platform.warehouse_id

    # Where the devices and the spend counters are.
    SPEND_STORAGE_ACCOUNT = azurerm_storage_account.spend.name
    SPEND_TABLE           = join(",", sort([for table in azurerm_storage_table.spend : table.name]))
    }, length(var.apps) == 0 ? {} : {

    # Without GATEWAY_APPS the service answers no app at all.
    GATEWAY_APPS = jsonencode({ for name, app in var.apps : name => merge(
      { app_id = app.app_id, models = sort(app.models), trace_experiment = databricks_mlflow_experiment.traces[name].id },
      app.day_usd == null ? {} : { day_usd = app.day_usd },
    ) })
    INSTALL_DAY_USD      = tostring(var.limits.install_day_usd)
    INSTALL_MONTH_USD    = tostring(var.limits.install_month_usd)
    APP_DAY_USD          = tostring(var.limits.app_day_usd)
    PROVIDER_MONTH_USD   = tostring(var.limits.provider_month_usd)
    NEW_INSTALLS_PER_DAY = tostring(var.limits.new_installs_per_day)
    }, length(var.models.by_feature) == 0 ? {} : {

    GATEWAY_MODELS = jsonencode(var.models.by_feature)
    }, local.uses_foundry ? {

    FOUNDRY_ENDPOINT = local.foundry.gateway.base_url
  } : {})
}

data "terraform_remote_state" "foundation" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "ai-gateway-foundation.tfstate" })
}

data "terraform_remote_state" "bootstrap" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "bootstrap.tfstate" })
}

data "terraform_remote_state" "azure" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "azure.tfstate" })
}

data "terraform_remote_state" "databricks" {
  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "databricks.tfstate" })
}

data "terraform_remote_state" "foundry" {
  count = local.uses_foundry ? 1 : 0

  backend = "azurerm"
  config  = merge(local.backend, { container_name = "tfstate", key = "foundry.tfstate" })

  lifecycle {
    postcondition {
      condition     = can(self.outputs.account_id)
      error_message = "Deploy foundry/ first: it has not recorded its account yet."
    }
    postcondition {
      condition = length(setsubtract(
        [for model in concat([var.models.default], values(var.models.by_feature)) : trimprefix(model, "foundry/") if startswith(model, "foundry/")],
        try(self.outputs.gateway.models, []),
      )) == 0
      error_message = "models names a Foundry model that is not deployed. Add it in foundry/ and deploy that first."
    }
  }
}

# The gateway may call the models in Foundry and do nothing else there. By ID, because Microsoft is
# renaming these roles: this one is Cognitive Services OpenAI User.
resource "azurerm_role_assignment" "foundry" {
  count = local.uses_foundry ? 1 : 0

  scope              = local.foundry.account_id
  role_definition_id = "/subscriptions/${var.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"
  principal_id       = local.foundation.identity_object_id
  principal_type     = "ServicePrincipal"
}

# The environment moved to the foundation, because the gateway's address comes from it. This makes
# Terraform forget it here without deleting it. Only a deploy works that way: a destroy would still delete it.
# So after moving an existing environment, deploy here before any destroy.
removed {
  from = azapi_resource.environment

  lifecycle {
    destroy = false
  }
}

# Not azurerm: it always sends traffic, cooldown and polling settings, which express does not keep,
# so every plan would show a change (seen with 5.16.0). Only what express has is written here.
resource "azapi_resource" "app" {
  type      = "Microsoft.App/containerApps@2026-07-01"
  name      = "ca-${local.name}"
  parent_id = local.resource_group_id
  location  = local.settings.location
  tags      = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.foundation.identity_id]
  }

  body = {
    properties = {
      environmentId       = local.foundation.environment_id
      workloadProfileName = "Consumption" # the only one express has

      configuration = {
        activeRevisionsMode = "Single"
        ingress = {
          external      = true
          allowInsecure = false
          targetPort    = 8080
          transport     = "Http"
        }
      }

      template = {
        containers = [{
          name  = "gateway"
          image = var.image
          resources = {
            cpu    = 0.25
            memory = "0.5Gi"
          }
          env = [for name, value in local.environment : { name = name, value = value }]
        }]

        scale = {
          # No minimum: Azure then goes down to none while idle. It drops a written 0 and plans would differ.
          maxReplicas = 1
          # Azure adds this rule by itself. Naming it here keeps it from showing up as a change.
          rules = [{
            name = "http-scaler"
            http = { metadata = { concurrentRequests = "10" } }
          }]
        }
      }
    }
  }

  response_export_values = { hostname = "properties.configuration.ingress.fqdn" }

  # The deploy script puts each new build's digest here. Terraform sets it only when the app is made.
  lifecycle {
    ignore_changes = [body.properties.template.containers[0].image]
  }
}
