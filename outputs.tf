output "created_directory_path" {
  description = "Full workspace path of the smoke-test directory managed by Terraform."
  value       = databricks_directory.tf_smoke_test.path
}
