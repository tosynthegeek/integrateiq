mock_provider "azurerm" {
  mock_resource "azurerm_resource_group" {
    defaults = { id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/demo-rg" }
  }
}
variables {
  prefix         = "sampleiq"
  location       = "westeurope"
  budget         = { start_date = "2026-12-01T00:00:00Z", monthly = 200, email = "demo@example.org" }
  entra          = { tenant_id = "11111111-1111-1111-1111-111111111111", api_id = "22222222-2222-2222-2222-222222222222", client_id = "33333333-3333-3333-3333-333333333333" }
  db_admin_group = { name = "pg-admins", object_id = "44444444-4444-4444-4444-444444444444" }
}
run "foundation" {
  command = plan
  assert {
    condition     = length(azurerm_container_app.service) == 0 && length(azurerm_container_app_job.migration) == 0 && !azurerm_postgresql_flexible_server.db.public_network_access_enabled && !azurerm_postgresql_flexible_server.db.authentication[0].password_auth_enabled && !azurerm_servicebus_namespace.broker.local_auth_enabled && !azurerm_storage_account.store["inputs"].shared_access_key_enabled
    error_message = "The foundation must use managed identity with no application traffic."
  }
}
run "migration_only" {
  command = plan
  variables { bootstrap_digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" }
  assert {
    condition     = length(azurerm_container_app_job.migration) == 1 && length(azurerm_container_app.service) == 0
    error_message = "Release migration must be possible before serving."
  }
}
run "core" {
  command = plan
  variables {
    bootstrap_digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    serve            = true
  }
  assert {
    condition     = length(azurerm_container_app.service) == 3 && length(azurerm_cognitive_account.ai) == 0 && length(azurerm_search_service.search) == 0 && length(azurerm_container_app.service["worker"].ingress) == 0 && azurerm_container_app.service["api"].ingress[0].external_enabled && length(azurerm_function_app_flex_consumption.timer) == 1
    error_message = "Core must run independently with API-only ingress."
  }
}
run "with_ai" {
  command = plan
  variables {
    bootstrap_digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    serve            = true
    ai = {
      chat      = { deployment = "chat", model = "test", version = "1", sku = "Standard", capacity = 1 }
      embedding = { deployment = "embed", model = "test", version = "1", sku = "Standard", capacity = 1 }
      index     = "references"
    }
  }
  assert {
    condition     = length(azurerm_cognitive_deployment.models) == 2 && length(azurerm_container_app.service) == 5 && length(azurerm_role_assignment.search) == 2
    error_message = "Optional AI requires models and distinct diagnosis and indexing processes."
  }
}
