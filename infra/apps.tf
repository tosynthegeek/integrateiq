locals {
  image = var.bootstrap_digest == null ? null : "${azurerm_container_registry.images.login_server}/integrateiq@${var.bootstrap_digest}"
  env = { for name, id in azurerm_user_assigned_identity.role : name => merge({
    APP_ENV = var.environment
    AZURE = jsonencode({
      client_id          = id.client_id
      storage_account    = azurerm_storage_account.store["inputs"].name
      vault              = azurerm_key_vault.vault.name
      timer_client_id    = name == "api" ? azurerm_user_assigned_identity.role["timer"].client_id : null
      timer_principal_id = name == "api" ? azurerm_user_assigned_identity.role["timer"].principal_id : null
      credentials        = var.credentials
      webhooks           = name == "api" ? var.webhooks : {}
    })
    AUTH_BACKEND          = "entra"
    ENTRA                 = jsonencode(var.entra)
    DATABASE_URL          = "postgresql+asyncpg://${id.name}@${azurerm_postgresql_flexible_server.db.fqdn}/${azurerm_postgresql_flexible_server_database.app.name}"
    BROKER_BACKEND        = "service_bus"
    SERVICE_BUS_NAMESPACE = azurerm_servicebus_namespace.broker.name
    REST_ALLOWED_ORIGINS  = jsonencode(var.origins.rest)
    SOAP_ALLOWED_ORIGINS  = jsonencode(var.origins.soap)
    TELEMETRY_BACKEND     = name == "migrate" ? "disabled" : "azure"
  }, contains(["api", "diagnostics", "indexer"], name) ? local.ai_env : {}) }
  commands = {
    api            = null
    worker         = ["python", "-m", "integrateiq.workers"]
    reconciliation = ["python", "-m", "integrateiq.workers.reconciliation"]
    diagnostics    = ["python", "-m", "integrateiq.workers.diagnostics"]
    indexer        = ["python", "-m", "integrateiq.workers.diagnostics", "--index"]
  }
}
resource "azurerm_container_app_job" "migration" {
  count                        = var.bootstrap_digest == null ? 0 : 1
  name                         = "${local.p}-migrate"
  resource_group_name          = local.rg
  location                     = local.region
  container_app_environment_id = azurerm_container_app_environment.apps.id
  replica_timeout_in_seconds   = 900
  replica_retry_limit          = 0
  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.role["migrate"].id]
  }
  registry {
    server   = azurerm_container_registry.images.login_server
    identity = azurerm_user_assigned_identity.role["migrate"].id
  }
  template {
    container {
      name    = "migrate"
      image   = local.image
      cpu     = 0.5
      memory  = "1Gi"
      command = ["python", "-m", "integrateiq.workers.migrate"]
      dynamic "env" {
        for_each = local.env["migrate"]
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }
  depends_on = [azurerm_role_assignment.pull]
  lifecycle { ignore_changes = [template[0].container[0].image] }
}
resource "azurerm_container_app" "service" {
  for_each                     = var.serve ? local.roles : toset([])
  name                         = "${local.p}-${each.key}"
  resource_group_name          = local.rg
  container_app_environment_id = azurerm_container_app_environment.apps.id
  revision_mode                = "Single"
  max_inactive_revisions       = 5
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.role[each.key].id]
  }
  registry {
    server   = azurerm_container_registry.images.login_server
    identity = azurerm_user_assigned_identity.role[each.key].id
  }
  secret {
    name  = "monitor"
    value = azurerm_application_insights.monitor.connection_string
  }
  dynamic "ingress" {
    for_each = each.key == "api" ? [1] : []
    content {
      external_enabled           = true
      allow_insecure_connections = false
      target_port                = 8000
      traffic_weight {
        latest_revision = true
        percentage      = 100
      }
    }
  }
  template {
    min_replicas = 1
    max_replicas = each.key == "api" ? 3 : 1
    container {
      name    = each.key
      image   = local.image
      cpu     = 0.5
      memory  = "1Gi"
      command = local.commands[each.key]
      dynamic "env" {
        for_each = local.env[each.key]
        content {
          name  = env.key
          value = env.value
        }
      }
      env {
        name        = "APPLICATIONINSIGHTS_CONNECTION_STRING"
        secret_name = "monitor"
      }
      dynamic "readiness_probe" {
        for_each = each.key == "api" ? [1] : []
        content {
          transport        = "HTTP"
          port             = 8000
          path             = "/health/ready"
          interval_seconds = 10
          timeout          = 4
        }
      }
      dynamic "liveness_probe" {
        for_each = each.key == "api" ? [1] : []
        content {
          transport        = "HTTP"
          port             = 8000
          path             = "/health/live"
          interval_seconds = 15
          initial_delay    = 20
        }
      }
    }
  }
  depends_on = [azurerm_role_assignment.pull, azurerm_role_assignment.broker, azurerm_role_assignment.inputs, azurerm_role_assignment.vault]
  lifecycle { ignore_changes = [template[0].container[0].image] }
}
output "api_url" { value = var.serve ? "https://${azurerm_container_app.service["api"].ingress[0].fqdn}" : null }

