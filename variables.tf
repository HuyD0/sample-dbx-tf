variable "directory_name" {
  description = "Name of the empty smoke-test directory to create under the authenticated user's Databricks home."
  type        = string
  default     = "terraform-local-test"

  validation {
    condition     = length(trimspace(var.directory_name)) > 0 && !strcontains(var.directory_name, "/") && !strcontains(var.directory_name, "\\")
    error_message = "directory_name must be a non-empty single directory name, without slashes."
  }
}
