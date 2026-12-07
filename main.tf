# Look up the authenticated user's workspace home directory.
data "databricks_current_user" "me" {}

# Create a small, empty directory as a non-compute connectivity smoke test.
resource "databricks_directory" "tf_smoke_test" {
  path = "${data.databricks_current_user.me.home}/${var.directory_name}"
}
