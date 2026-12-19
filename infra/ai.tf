resource "azurerm_cognitive_account" "ai" {
  count                 = var.ai == null ? 0 : 1
  name                  = "${local.p}-openai"
  resource_group_name   = local.rg
  location              = local.region
  kind                  = "OpenAI"
  sku_name              = "S0"
  custom_subdomain_name = "${local.p}-openai"
  local_auth_enabled    = false
}
resource "azurerm_cognitive_deployment" "models" {
  for_each             = var.ai == null ? {} : { chat = var.ai.chat, embedding = var.ai.embedding }
  name                 = each.value.deployment
  cognitive_account_id = azurerm_cognitive_account.ai[0].id
  model {
    format  = "OpenAI"
    name    = each.value.model
    version = each.value.version
  }
  sku {
    name     = each.value.sku
    capacity = each.value.capacity
  }
}
resource "azurerm_search_service" "search" {
  count                        = var.ai == null ? 0 : 1
  name                         = "${local.p}-search"
  resource_group_name          = local.rg
  location                     = local.region
  sku                          = "basic"
  local_authentication_enabled = false
}
locals {
  ai_env = var.ai == null ? {} : {
    AI_BACKEND                        = "azure"
    RETRIEVAL_BACKEND                 = "azure"
    AZURE_OPENAI_ENDPOINT             = "https://${local.p}-openai.openai.azure.com"
    AZURE_OPENAI_CHAT_DEPLOYMENT      = var.ai.chat.deployment
    AZURE_OPENAI_EMBEDDING_DEPLOYMENT = var.ai.embedding.deployment
    AZURE_SEARCH_ENDPOINT             = "https://${local.p}-search.search.windows.net"
    AZURE_SEARCH_INDEX                = var.ai.index
  }
}

