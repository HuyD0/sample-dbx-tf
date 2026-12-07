# Create a small, empty directory at the root of the Databricks workspace.
resource "databricks_directory" "tf_smoke_test" {
  path = "/${var.directory_name}"
}

# Optional example: grant the signed-in user CAN_MANAGE on this folder.
# The folder creator already has CAN_MANAGE, so this is mainly a learning example.
# Uncomment these blocks to try it. Review existing folder permissions first.
# data "databricks_current_user" "me" {}
#
# resource "databricks_permissions" "tf_smoke_test" {
#   directory_path = databricks_directory.tf_smoke_test.path
#
#   access_control {
#     user_name       = data.databricks_current_user.me.user_name
#     permission_level = "CAN_MANAGE"
#   }
# }
