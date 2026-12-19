from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def header_safe(value: SecretStr) -> SecretStr:
    token = value.get_secret_value()
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("Invalid credential format")
    return value


class RestCredential(BaseModel):
    origin: str
    auth_type: Literal["bearer", "api_key"]
    value: SecretStr

    _validate_value = field_validator("value")(header_safe)


class WebhookEndpoint(BaseModel):
    organization_id: UUID
    workflow_id: UUID
    secret: SecretStr = Field(min_length=32)


class EntraConfig(BaseModel):
    tenant_id: UUID
    api_id: UUID
    client_id: UUID

    @property
    def issuer(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"


class CredentialBinding(BaseModel):
    origin: str
    auth_type: Literal["bearer", "api_key"]


class WebhookBinding(BaseModel):
    organization_id: UUID
    workflow_id: UUID


class AzureConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: UUID
    storage_account: str = Field(pattern=r"^[a-z0-9]{3,24}$")
    vault: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]$")
    timer_principal_id: UUID | None = None
    timer_client_id: UUID | None = None
    credentials: dict[UUID, dict[str, CredentialBinding]] = Field(default_factory=dict)
    webhooks: dict[UUID, WebhookBinding] = Field(default_factory=dict)


@dataclass(frozen=True)
class ChatTarget:
    endpoint: str
    model: str
    key: SecretStr | None = field(default=None, repr=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", hide_input_in_errors=True
    )

    app_env: Literal["development", "test", "staging", "production"] = "development"
    azure: AzureConfig | None = None
    telemetry_backend: Literal["disabled", "console", "azure"] = "disabled"
    trace_sample_ratio: float = Field(default=0.1, ge=0, le=1)
    applicationinsights_connection_string: SecretStr | None = None
    app_debug: bool = False
    broker_backend: Literal["local", "emulator", "service_bus"] = "local"
    service_bus_namespace: str | None = Field(
        default=None, pattern=r"^[a-zA-Z][a-zA-Z0-9-]{4,48}[a-zA-Z0-9]$"
    )
    service_bus_queue: str = Field(
        default="executions", pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,128}$"
    )
    assistant_retention_hours: int = Field(default=24, ge=1, le=720)
    ai_backend: Literal[
        "disabled", "fixture", "azure", "gemini", "ollama", "openai"
    ] = "disabled"
    ai_gemini_model: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9_.-]{1,100}$"
    )
    ai_gemini_api_key: SecretStr | None = None
    ai_openai_model: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9_.-]{1,100}$"
    )
    ai_openai_api_key: SecretStr | None = None
    ai_ollama_model: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9_.:/-]{1,128}$"
    )
    ai_ollama_host: Literal["127.0.0.1", "host.docker.internal"] = "127.0.0.1"
    retrieval_backend: Literal["postgres", "azure"] = "postgres"
    azure_openai_endpoint: str | None = Field(
        default=None, pattern=r"^https://[a-z0-9-]+\.openai\.azure\.com/?$"
    )
    azure_openai_chat_deployment: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9_.-]{1,80}$"
    )
    azure_openai_embedding_deployment: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9_.-]{1,80}$"
    )
    azure_search_endpoint: str | None = Field(
        default=None, pattern=r"^https://[a-z0-9-]+\.search\.windows\.net/?$"
    )
    azure_search_index: str | None = Field(default=None, pattern=r"^[a-z0-9-]{2,128}$")
    auth_backend: Literal["disabled", "local_dev", "entra"] = "disabled"
    entra: EntraConfig | None = None
    local_auth_tokens: dict[str, SecretStr] = Field(default_factory=dict)
    local_webhook_endpoints: dict[UUID, WebhookEndpoint] = Field(default_factory=dict)
    local_storage_path: Path = Path(".local/storage")
    soap_allowed_origins: list[str] = Field(default_factory=list)
    rest_allowed_origins: list[str] = Field(default_factory=list)
    local_rest_credentials: dict[UUID, dict[str, RestCredential]] = Field(
        default_factory=dict
    )
    sftp_host: Literal["127.0.0.1", "logistics-sftp"] = "127.0.0.1"
    local_sftp_keys: Path | None = None
    accounting_host: Literal["127.0.0.1", "external-postgres"] = "127.0.0.1"
    local_postgres_credentials: dict[UUID, dict[str, SecretStr]] = Field(
        default_factory=dict
    )
    local_sqlserver_credentials: dict[UUID, dict[str, SecretStr]] = Field(
        default_factory=dict
    )
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://integrateiq:localdev@127.0.0.1:55432/integrateiq"
    )

    @property
    def chat_target(self) -> ChatTarget | None:
        """Resolve only the selected provider. Never reuse another provider's key."""
        if self.ai_backend in {"disabled", "fixture"}:
            return None
        if self.ai_backend == "azure":
            if not self.azure_openai_endpoint or not self.azure_openai_chat_deployment:
                raise ValueError("Azure requires an endpoint and chat deployment")
            return ChatTarget(
                self.azure_openai_endpoint, self.azure_openai_chat_deployment
            )
        if self.ai_backend == "ollama":
            if self.app_env not in {"development", "test"} or not self.ai_ollama_model:
                raise ValueError("Ollama requires a local environment and model")
            return ChatTarget(
                f"http://{self.ai_ollama_host}:11434/v1/", self.ai_ollama_model
            )
        if self.ai_backend == "gemini":
            endpoint = "https://generativelanguage.googleapis.com/v1beta/openai/"
            model, key = self.ai_gemini_model, self.ai_gemini_api_key
        elif self.ai_backend == "openai":
            endpoint = "https://api.openai.com/v1/"
            model, key = self.ai_openai_model, self.ai_openai_api_key
        else:
            raise ValueError("Unsupported AI backend")
        if not model or not key:
            raise ValueError(f"{self.ai_backend} requires a model and API key")
        return ChatTarget(endpoint, model, header_safe(key))

    @model_validator(mode="after")
    def validate_environment(self) -> Self:
        local = self.app_env in {"development", "test"}
        if self.ai_backend == "fixture" and not local:
            raise ValueError("Fixture diagnosis requires development or test")
        target = self.chat_target
        if self.retrieval_backend == "azure" and not (
            target
            and self.azure_openai_endpoint
            and self.azure_search_endpoint
            and self.azure_search_index
            and self.azure_openai_embedding_deployment
        ):
            raise ValueError(
                "Azure retrieval requires a model, endpoint, index and embeddings"
            )
        if self.broker_backend == "emulator" and not local:
            raise ValueError("The Service Bus emulator requires development or test")
        if self.broker_backend == "service_bus" and not self.service_bus_namespace:
            raise ValueError("SERVICE_BUS_NAMESPACE is required for Service Bus")
        if self.app_debug and not local:
            raise ValueError("APP_DEBUG is allowed only in development and test")
        if not local and (self.auth_backend == "local_dev" or self.local_auth_tokens):
            raise ValueError("Local authentication requires development or test")
        if not local and self.local_sftp_keys is not None:
            raise ValueError("Local SFTP keys require development or test")
        if not local and self.local_postgres_credentials:
            raise ValueError("Local PostgreSQL credentials require development or test")
        if not local and self.local_sqlserver_credentials:
            raise ValueError("Local SQL Server settings require development or test")
        if not local and self.local_webhook_endpoints:
            raise ValueError("Local webhooks require development or test")
        if not local and (
            self.local_rest_credentials
            or any(not url.startswith("https://") for url in self.rest_allowed_origins)
        ):
            raise ValueError("Local REST settings require development or test")
        if not local and any(
            not url.startswith("https://") for url in self.soap_allowed_origins
        ):
            raise ValueError("Local SOAP settings require development or test")
        if self.auth_backend == "entra":
            if not self.entra or self.entra.api_id == self.entra.client_id:
                raise ValueError("ENTRA requires distinct API and SPA registrations")
            if self.local_auth_tokens:
                raise ValueError("Remove LOCAL_AUTH_TOKENS when using Entra")
        if self.auth_backend == "local_dev":
            tokens = [
                value.get_secret_value() for value in self.local_auth_tokens.values()
            ]
            if not tokens or len(tokens) != len(set(tokens)):
                raise ValueError("Provide a unique LOCAL_AUTH_TOKENS value per user")
            if any(
                not token.isascii()
                or not token.isprintable()
                or " " in token
                or not token
                for token in tokens
            ):
                raise ValueError("Local tokens must be nonempty ASCII without spaces")
        try:
            url = make_url(self.database_url.get_secret_value())
        except ArgumentError, ValueError:
            raise ValueError("Invalid DATABASE_URL") from None
        if url.drivername != "postgresql+asyncpg" or not url.database:
            raise ValueError("DATABASE_URL must specify a postgresql+asyncpg database")
        if not local and url.password == "localdev":
            raise ValueError("Local database credentials require development or test")
        if (
            self.telemetry_backend == "azure"
            and not self.applicationinsights_connection_string
        ):
            raise ValueError(
                "Azure Monitor requires APPLICATIONINSIGHTS_CONNECTION_STRING"
            )
        if not local and (
            not self.azure
            or self.broker_backend != "service_bus"
            or self.auth_backend != "entra"
        ):
            raise ValueError("Hosted environments require AZURE, Entra and Service Bus")
        if self.azure:
            if (
                url.password is not None
                or not url.username
                or not url.host
                or not url.host.endswith(".postgres.database.azure.com")
                or url.port not in (None, 5432)
                or url.query
            ):
                raise ValueError(
                    "Azure requires a passwordless Flexible Server DATABASE_URL"
                )
            if bool(self.azure.timer_client_id) != bool(self.azure.timer_principal_id):
                raise ValueError("Provide both timer identity IDs")
        return self
