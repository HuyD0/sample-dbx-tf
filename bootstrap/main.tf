# The part that stays up: where every folder keeps its state. Who the pipeline is, is in
# pipelines.tf, and what GitHub demands before it lets it run is in github.tf.
# Everything else can be destroyed and rebuilt without touching this.

locals {
  settings = jsondecode(file("${path.module}/../settings.json"))
  backend  = jsondecode(file("${path.module}/../backend.json"))

  tags = merge(local.settings.tags, { workload = "tfstate", env = "shared" })
}

data "azurerm_client_config" "me" {}

# --- State storage ---

resource "azurerm_resource_group" "state" {
  name     = local.backend.resource_group_name
  location = local.settings.location
  tags     = local.tags
}

resource "azurerm_storage_account" "state" {
  name                            = local.backend.storage_account_name
  resource_group_name             = azurerm_resource_group.state.name
  location                        = azurerm_resource_group.state.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  https_traffic_only_enabled      = true
  tags                            = local.tags

  blob_properties {
    versioning_enabled = true
  }

  # Losing this loses track of everything the other folders built.
  lifecycle {
    prevent_destroy = true
  }
}

# State of everything but the gateway.
resource "azurerm_storage_container" "state" {
  name                  = "tfstate"
  storage_account_id    = azurerm_storage_account.state.id
  container_access_type = "private"
}

# The gateway's state. Separate, so its pipeline cannot change the rest.
resource "azurerm_storage_container" "pipeline_state" {
  name                  = "tfstate-pipeline"
  storage_account_id    = azurerm_storage_account.state.id
  container_access_type = "private"
}

# Copies of the terraform.tfvars files, which Git ignores: 'make settings-save'.
# Apart from the state, so that the pipeline cannot read them.
resource "azurerm_storage_container" "settings" {
  name                  = "settings"
  storage_account_id    = azurerm_storage_account.state.id
  container_access_type = "private"
}

# Being Owner of the subscription does not include reading or writing blobs.
resource "azurerm_role_assignment" "me" {
  scope                = azurerm_storage_account.state.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = data.azurerm_client_config.me.object_id
}
