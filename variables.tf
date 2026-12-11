variable "databricks_profile" {
  description = "Name of the Databricks CLI profile to sign in with, as created by 'databricks auth login --profile'."
  type        = string
  default     = "sample-dbx-tf"
}

variable "directory_name" {
  description = "Name of the empty test folder to create at the Databricks workspace root. Leave unset to use terraform-local-test-<your user name>."
  type        = string
  default     = null

  validation {
    condition     = var.directory_name == null || (can(regex("^[A-Za-z0-9._-]+$", var.directory_name)) && !contains([".", ".."], coalesce(var.directory_name, ".")))
    error_message = "directory_name must be a single folder name using only letters, numbers, '.', '_' and '-' (no spaces or slashes), and must not be '.' or '..'."
  }
}
