resource "azurerm_service_plan" "timer" {
  count               = var.serve ? 1 : 0
  name                = "${local.p}-timer-plan"
  resource_group_name = local.rg
  location            = local.region
  os_type             = "Linux"
  sku_name            = "FC1"
}
resource "azurerm_function_app_flex_consumption" "timer" {
  count                                          = var.serve ? 1 : 0
  name                                           = "${local.p}-timer"
  resource_group_name                            = local.rg
  location                                       = local.region
  service_plan_id                                = azurerm_service_plan.timer[0].id
  runtime_name                                   = "python"
  runtime_version                                = "3.12"
  https_only                                     = true
  webdeploy_publish_basic_authentication_enabled = false
  storage_container_type                         = "blobContainer"
  storage_container_endpoint                     = "${azurerm_storage_account.store["timer"].primary_blob_endpoint}timer"
  storage_authentication_type                    = "UserAssignedIdentity"
  storage_user_assigned_identity_id              = azurerm_user_assigned_identity.role["timer"].id
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.role["timer"].id]
  }
  site_config { minimum_tls_version = "1.2" }
  app_settings = {
    AzureWebJobsStorage__accountName = azurerm_storage_account.store["timer"].name
    AzureWebJobsStorage__credential  = "managedidentity"
    AzureWebJobsStorage__clientId    = azurerm_user_assigned_identity.role["timer"].client_id
    DISPATCH_URL                     = "https://${azurerm_container_app.service["api"].ingress[0].fqdn}/internal/v1/tick"
    DISPATCH_SCOPE                   = "api://${var.entra.api_id}/.default"
    TIMER_CLIENT_ID                  = azurerm_user_assigned_identity.role["timer"].client_id
  }
  depends_on = [azurerm_role_assignment.timer, azurerm_storage_container.objects]
}
