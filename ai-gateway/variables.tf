# No defaults on purpose. Set these in terraform.tfvars, which Git ignores. The first ones must match settings.json.

variable "subscription_id" {
  description = "Azure subscription. The same one as in ai-gateway-foundation/."
  type        = string
}

variable "tenant_id" {
  description = "Entra tenant of that subscription."
  type        = string
}

variable "databricks_account_id" {
  description = "Databricks account that holds the workspace."
  type        = string
}

variable "image" {
  description = "Public image on GitHub's registry, fixed to an exact build: ghcr.io/OWNER/NAME@sha256:DIGEST. Used when the app is first made. After that the deploy script changes it."
  type        = string

  validation {
    condition     = can(regex("^ghcr\\.io/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", var.image))
    error_message = "image must look like ghcr.io/owner/name@sha256:<64 characters>. A tag can be moved to other code; a digest cannot."
  }
}

variable "anthropic" {
  description = "What the Anthropic Console gave you (docs/ai-gateway/CONSOLE-STEPS.md). The model is in models.auto.tfvars."
  type = object({
    organization_id    = string
    workspace_id       = string
    service_account_id = string
    federation_rule_id = string
  })
}

variable "models" {
  description = "Which model answers: a Claude model, openai/<model> or foundry/<deployment>. by_feature gives one name in apps' models another model than the default. Set in models.auto.tfvars, which is committed."
  type = object({
    default    = string
    by_feature = optional(map(string), {})
  })

  # The service refuses all apps when a name here is not one an app asks for.
  validation {
    condition     = alltrue([for name in keys(var.models.by_feature) : contains(flatten([for app in var.apps : tolist(app.models)]), name)])
    error_message = "Every name in by_feature must be in the models of one of the apps."
  }
  validation {
    condition     = alltrue([for model in concat([var.models.default], values(var.models.by_feature)) : can(regex("^((openai|foundry)/)?[a-z0-9][a-z0-9.-]*$", model))])
    error_message = "A model is a Claude model's name, openai/<model> or foundry/<deployment>."
  }
}

variable "openai" {
  description = "What OpenAI's settings gave you (docs/ai-gateway/CONSOLE-STEPS.md), and the model its test call uses."
  type = object({
    identity_provider_id = string
    service_account_id   = string
    model                = string
  })
}

variable "traced_apps" {
  description = "Apps whose model calls are traced. Each gets its own experiment and tables."
  type        = set(string)

  validation {
    condition     = alltrue([for app in var.traced_apps : can(regex("^[a-z][a-z0-9-]*$", app))])
    error_message = "App names are lower-case letters, numbers and hyphens, starting with a letter."
  }
}

variable "trace_app" {
  description = "The one of traced_apps whose experiment the service is told about. The service takes a single experiment today."
  type        = string

  validation {
    condition     = contains(var.traced_apps, var.trace_app)
    error_message = "trace_app must be one of traced_apps."
  }
}

variable "spend_tables" {
  description = "Tables for the spend counters."
  type        = set(string)
  default     = ["spend"]

  validation {
    condition     = alltrue([for table in var.spend_tables : can(regex("^[A-Za-z][A-Za-z0-9]{2,62}$", table))])
    error_message = "Table names are 3 to 63 letters and numbers, starting with a letter."
  }
  validation {
    condition     = length(var.spend_tables) == 1
    error_message = "The service uses exactly one table."
  }
}

variable "apps" {
  description = "iPhone apps that may use the gateway. The name must be one of traced_apps. app_id is the Apple team ID, a dot, and the bundle ID. models are the names the app asks for."
  type = map(object({
    app_id  = string
    models  = set(string)
    day_usd = optional(number)
  }))
  default = {}

  validation {
    condition     = alltrue([for name in keys(var.apps) : contains(var.traced_apps, name)])
    error_message = "Every app must also be in traced_apps."
  }
  validation {
    condition     = alltrue([for app in var.apps : can(regex("^[A-Z0-9]{10}\\.[A-Za-z0-9.-]+$", app.app_id)) && length(app.models) > 0])
    error_message = "app_id must look like TEAMID1234.com.example.app, and each app needs at least one model name."
  }

  # The service refuses all apps when one entry is wrong, so mistakes are caught here.
  validation {
    condition     = alltrue([for name in keys(var.apps) : can(regex("^[a-z][a-z0-9-]{0,29}$", name))]) && alltrue(flatten([for app in var.apps : [for model in app.models : can(regex("^[a-z][a-z0-9-]{0,39}$", model))]]))
    error_message = "App and model names are lower-case letters, numbers and hyphens, starting with a letter: at most 30 characters for an app, 40 for a model."
  }
  validation {
    condition     = length(distinct([for app in var.apps : app.app_id])) == length(var.apps)
    error_message = "Two apps cannot have the same app_id."
  }
  validation {
    condition     = alltrue([for app in var.apps : app.day_usd == null ? true : app.day_usd > 0 && app.day_usd <= 2000])
    error_message = "day_usd must be above 0 and at most 2000."
  }
}

variable "limits" {
  description = "Spending limits in US dollars, and how many new installs each app may add in a day. An install is one copy of one app on one phone."
  type = object({
    install_day_usd      = optional(number, 1)
    install_month_usd    = optional(number, 10)
    app_day_usd          = optional(number, 5)
    provider_month_usd   = optional(number, 90)
    new_installs_per_day = optional(number, 20)
  })
  default = {}

  validation {
    condition     = alltrue([for usd in [var.limits.install_day_usd, var.limits.install_month_usd, var.limits.app_day_usd, var.limits.provider_month_usd] : usd > 0 && usd <= 2000])
    error_message = "Each amount must be above 0 and at most 2000."
  }
  validation {
    condition     = var.limits.new_installs_per_day >= 1 && var.limits.new_installs_per_day <= 10000 && floor(var.limits.new_installs_per_day) == var.limits.new_installs_per_day
    error_message = "new_installs_per_day must be a whole number from 1 to 10000."
  }
}
