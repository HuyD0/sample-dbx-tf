# Create a small, empty directory at the root of the Databricks workspace.
resource "databricks_directory" "tf_smoke_test" {
  path = "/${var.directory_name}"
}
