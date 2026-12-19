resource "azurerm_user_assigned_identity" "role" {
  for_each            = setunion(local.roles, toset(["migrate", "timer"]))
  name                = "${local.p}-${each.key}"
  location            = local.region
  resource_group_name = local.rg
}
resource "azurerm_role_assignment" "pull" {
  for_each             = setunion(local.roles, toset(["migrate"]))
  scope                = azurerm_container_registry.images.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.role[each.key].principal_id
}
resource "azurerm_role_assignment" "broker" {
  for_each             = toset(["Sender", "Receiver"])
  scope                = azurerm_servicebus_queue.executions.id
  role_definition_name = "Azure Service Bus Data ${each.key}"
  principal_id         = azurerm_user_assigned_identity.role["worker"].principal_id
}
resource "azurerm_role_assignment" "vault" {
  for_each             = toset(["api", "worker", "reconciliation"])
  scope                = azurerm_key_vault.vault.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.role[each.key].principal_id
}
resource "azurerm_role_assignment" "inputs" {
  for_each             = { api = "Contributor", worker = "Reader", reconciliation = "Reader" }
  scope                = azurerm_storage_container.objects["inputs"].id
  role_definition_name = "Storage Blob Data ${each.value}"
  principal_id         = azurerm_user_assigned_identity.role[each.key].principal_id
}
resource "azurerm_role_assignment" "timer" {
  scope                = azurerm_storage_account.store["timer"].id
  role_definition_name = "Storage Blob Data Owner"
  principal_id         = azurerm_user_assigned_identity.role["timer"].principal_id
}
resource "azurerm_role_assignment" "inference" {
  for_each             = var.ai == null ? toset([]) : toset(["api", "diagnostics", "indexer"])
  scope                = azurerm_cognitive_account.ai[0].id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = azurerm_user_assigned_identity.role[each.key].principal_id
}
resource "azurerm_role_assignment" "search" {
  for_each             = var.ai == null ? {} : { diagnostics = "Reader", indexer = "Contributor" }
  scope                = azurerm_search_service.search[0].id
  role_definition_name = "Search Index Data ${each.value}"
  principal_id         = azurerm_user_assigned_identity.role[each.key].principal_id
}
output "principals" {
  value = { for role, id in azurerm_user_assigned_identity.role : role => { name = id.name, object_id = id.principal_id } }
}
