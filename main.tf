terraform {
  required_providers {
    databricks = {
      source  = "databricks/databricks"
      version = "~> 1.59"
    }
  }
}

# Uses DATABRICKS_HOST and your local Databricks CLI OAuth session.
provider "databricks" {}

data "databricks_current_user" "me" {}

# A lightweight, non-compute smoke test in your own workspace home directory.
resource "databricks_directory" "tf_smoke_test" {
  path = "${data.databricks_current_user.me.home}/terraform-local-test"
}

output "created_directory_path" {
  description = "Workspace directory managed by this Terraform example."
  value       = databricks_directory.tf_smoke_test.path
}
