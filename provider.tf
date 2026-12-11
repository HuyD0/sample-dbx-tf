# The provider signs in with the Databricks CLI profile named by
# var.databricks_profile. Create that profile with 'databricks auth login'
# (see README.md step 3).
provider "databricks" {
  profile = var.databricks_profile
}
