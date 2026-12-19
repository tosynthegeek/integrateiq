resource "azurerm_container_registry" "images" {
  name                = "${local.p}acr"
  resource_group_name = local.rg
  location            = local.region
  sku                 = "Basic"
  admin_enabled       = false
}
resource "azurerm_log_analytics_workspace" "logs" {
  name                = "${local.p}-logs"
  resource_group_name = local.rg
  location            = local.region
  sku                 = "PerGB2018"
  retention_in_days   = 30
}
resource "azurerm_application_insights" "monitor" {
  name                = "${local.p}-monitor"
  location            = local.region
  resource_group_name = local.rg
  application_type    = "web"
  workspace_id        = azurerm_log_analytics_workspace.logs.id
  retention_in_days   = 30
}
resource "azurerm_container_app_environment" "apps" {
  name                       = "${local.p}-apps"
  resource_group_name        = local.rg
  location                   = local.region
  log_analytics_workspace_id = azurerm_log_analytics_workspace.logs.id
  infrastructure_subnet_id   = azurerm_subnet.apps.id
  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}
resource "azurerm_servicebus_namespace" "broker" {
  name                = "${local.p}-bus"
  location            = local.region
  resource_group_name = local.rg
  sku                 = "Standard"
  local_auth_enabled  = false
  minimum_tls_version = "1.2"
}
resource "azurerm_servicebus_queue" "executions" {
  name                                 = "executions"
  namespace_id                         = azurerm_servicebus_namespace.broker.id
  max_delivery_count                   = 10
  lock_duration                        = "PT1M"
  dead_lettering_on_message_expiration = true
}
resource "azurerm_key_vault" "vault" {
  name                       = "${local.p}-vault"
  location                   = local.region
  resource_group_name        = local.rg
  tenant_id                  = var.entra.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = true
}
resource "azurerm_storage_account" "store" {
  for_each                        = toset(["inputs", "timer"])
  name                            = "${local.p}${each.key}"
  resource_group_name             = local.rg
  location                        = local.region
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  allow_nested_items_to_be_public = false
}
resource "azurerm_storage_container" "objects" {
  for_each              = azurerm_storage_account.store
  name                  = each.key
  storage_account_id    = each.value.id
  container_access_type = "private"
}
resource "azurerm_storage_management_policy" "inputs" {
  storage_account_id = azurerm_storage_account.store["inputs"].id
  rule {
    name    = "cool-old-inputs"
    enabled = true
    filters {
      blob_types   = ["blockBlob"]
      prefix_match = ["inputs/"]
    }
    actions {
      base_blob { tier_to_cool_after_days_since_modification_greater_than = 30 }
    }
  }
}
output "registry" { value = azurerm_container_registry.images.login_server }
output "vault_uri" { value = azurerm_key_vault.vault.vault_uri }
output "queue" { value = azurerm_servicebus_queue.executions.id }
output "payload_endpoint" { value = azurerm_storage_account.store["inputs"].primary_blob_endpoint }

