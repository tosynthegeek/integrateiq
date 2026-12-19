variable "prefix" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9]{5,12}$", var.prefix))
    error_message = "Use a unique lowercase alphanumeric prefix of 6 to 13 characters."
  }
}
variable "location" { type = string }
variable "environment" {
  type    = string
  default = "staging"
  validation {
    condition     = contains(["staging", "production"], var.environment)
    error_message = "Use staging or production."
  }
}
variable "entra" {
  type = object({ tenant_id = string, api_id = string, client_id = string })
}
variable "db_admin_group" { type = object({ name = string, object_id = string }) }
variable "budget" { type = object({ start_date = string, monthly = number, email = string }) }
variable "bootstrap_digest" {
  type    = string
  default = null
  validation {
    condition     = var.bootstrap_digest == null || can(regex("^sha256:[0-9a-f]{64}$", var.bootstrap_digest))
    error_message = "Use a registry digest."
  }
}
variable "serve" {
  type    = bool
  default = false
}
variable "ai" {
  type = object({
    chat      = object({ deployment = string, model = string, version = string, sku = string, capacity = number })
    embedding = object({ deployment = string, model = string, version = string, sku = string, capacity = number })
    index     = string
  })
  default = null
}
variable "origins" {
  type    = object({ rest = list(string), soap = list(string) })
  default = { rest = [], soap = [] }
}
variable "credentials" {
  type    = map(map(object({ origin = string, auth_type = string })))
  default = {}
}
variable "webhooks" {
  type    = map(object({ organization_id = string, workflow_id = string }))
  default = {}
}
locals {
  p      = var.prefix
  rg     = azurerm_resource_group.main.name
  region = azurerm_resource_group.main.location
  roles  = toset(concat(["api", "worker", "reconciliation"], var.ai == null ? [] : ["diagnostics", "indexer"]))
}
resource "azurerm_resource_group" "main" {
  name     = "${local.p}-rg"
  location = var.location
  lifecycle {
    precondition {
      condition     = !var.serve || var.bootstrap_digest != null
      error_message = "Bootstrap the migration job before enabling serving."
    }
  }
}
resource "azurerm_consumption_budget_resource_group" "monthly" {
  name              = "${local.p}-spend"
  resource_group_id = azurerm_resource_group.main.id
  amount            = var.budget.monthly
  time_grain        = "Monthly"
  time_period { start_date = var.budget.start_date }
  notification {
    enabled        = true
    threshold      = 80
    operator       = "GreaterThanOrEqualTo"
    contact_emails = [var.budget.email]
  }
}
