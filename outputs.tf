output "created_directory_path" {
  description = "Full workspace path of the test folder managed by Terraform."
  value       = databricks_directory.tf_smoke_test.path
}

output "workspace_url" {
  description = "URL of the Databricks workspace Terraform signed in to."
  value       = data.databricks_current_user.me.workspace_url
}
