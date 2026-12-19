resource "azurerm_virtual_network" "app" {
  name                = "${local.p}-network"
  location            = local.region
  resource_group_name = local.rg
  address_space       = ["10.71.0.0/16"]
}
resource "azurerm_subnet" "apps" {
  name                 = "apps"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.app.name
  address_prefixes     = ["10.71.0.0/23"]
  delegation {
    name = "apps"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}
resource "azurerm_subnet" "db" {
  name                 = "database"
  resource_group_name  = local.rg
  virtual_network_name = azurerm_virtual_network.app.name
  address_prefixes     = ["10.71.2.0/24"]
  delegation {
    name = "flex"
    service_delegation {
      name    = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}
resource "azurerm_private_dns_zone" "db" {
  name                = "${local.p}.private.postgres.database.azure.com"
  resource_group_name = local.rg
}
resource "azurerm_private_dns_zone_virtual_network_link" "db" {
  name                  = "db-link"
  resource_group_name   = local.rg
  private_dns_zone_name = azurerm_private_dns_zone.db.name
  virtual_network_id    = azurerm_virtual_network.app.id
}
resource "azurerm_postgresql_flexible_server" "db" {
  name                          = "${local.p}-pg"
  resource_group_name           = local.rg
  location                      = local.region
  version                       = "18"
  sku_name                      = "GP_Standard_D2ds_v5"
  storage_mb                    = 32768
  backup_retention_days         = 14
  delegated_subnet_id           = azurerm_subnet.db.id
  private_dns_zone_id           = azurerm_private_dns_zone.db.id
  public_network_access_enabled = false
  authentication {
    active_directory_auth_enabled = true
    password_auth_enabled         = false
    tenant_id                     = var.entra.tenant_id
  }
  depends_on = [azurerm_private_dns_zone_virtual_network_link.db]
}
resource "azurerm_postgresql_flexible_server_active_directory_administrator" "db" {
  server_name         = azurerm_postgresql_flexible_server.db.name
  resource_group_name = local.rg
  tenant_id           = var.entra.tenant_id
  object_id           = var.db_admin_group.object_id
  principal_name      = var.db_admin_group.name
  principal_type      = "Group"
}
resource "azurerm_postgresql_flexible_server_database" "app" {
  name      = "integrateiq"
  server_id = azurerm_postgresql_flexible_server.db.id
  collation = "en_US.utf8"
  charset   = "UTF8"
}
output "database_host" { value = azurerm_postgresql_flexible_server.db.fqdn }
