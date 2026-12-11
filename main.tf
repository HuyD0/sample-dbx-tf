# Look up the signed-in user. A short form of their user name is added to the default folder name so
# that several people can follow the README in the same workspace without
# creating the same folder.
data "databricks_current_user" "me" {}

locals {
  user_suffix    = lower(data.databricks_current_user.me.alphanumeric)
  directory_name = coalesce(var.directory_name, "terraform-local-test-${local.user_suffix}")
}

# Create a small, empty directory at the root of the Databricks workspace.
resource "databricks_directory" "tf_smoke_test" {
  path = "/${local.directory_name}"
}

# Optional example: grant the signed-in user CAN_MANAGE on this folder.
# The folder creator already has CAN_MANAGE, so this is mainly a learning example.
# Uncomment this block to try it. Review existing folder permissions first.
# resource "databricks_permissions" "tf_smoke_test" {
#   directory_path = databricks_directory.tf_smoke_test.path
#
#   access_control {
#     user_name        = data.databricks_current_user.me.user_name
#     permission_level = "CAN_MANAGE"
#   }
# }
