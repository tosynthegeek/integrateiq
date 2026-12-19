"""Managed credentials and immutable tenant-scoped input objects."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from uuid import UUID

from azure.identity.aio import ManagedIdentityCredential
from azure.keyvault.secrets.aio import SecretClient
from azure.storage.blob.aio import BlobClient

from integrateiq.core.config import AzureConfig, Settings, WebhookEndpoint


def identity(config: AzureConfig) -> ManagedIdentityCredential:
    return ManagedIdentityCredential(client_id=str(config.client_id))


async def database_password(config: AzureConfig) -> str:
    try:
        async with asyncio.timeout(10), identity(config) as credential:
            token = await credential.get_token(
                "https://ossrdbms-aad.database.windows.net/.default"
            )
            return token.token
    except Exception:
        raise OSError("Database identity unavailable") from None


async def secret(config: AzureConfig, tenant: UUID, kind: str, ref: str) -> str:
    # Hex preserves case and distinguishes hyphens and underscores in references.
    key = f"{tenant.hex}-{kind}-{sha256(ref.encode()).hexdigest()}"
    try:
        async with (
            asyncio.timeout(5),
            identity(config) as credential,
            SecretClient(
                vault_url=f"https://{config.vault}.vault.azure.net",
                credential=credential,
                retry_total=0,
            ) as client,
        ):
            value = (await client.get_secret(key)).value
            if not value:
                raise ValueError
            return value
    except Exception:
        raise OSError("Credential unavailable") from None


async def webhook(settings: Settings, key: UUID) -> WebhookEndpoint | None:
    config = settings.azure
    if not config:
        return settings.local_webhook_endpoints.get(key)
    binding = config.webhooks.get(key)
    if not binding:
        return None
    value = await secret(config, binding.organization_id, "hook", key.hex)
    try:
        return WebhookEndpoint.model_validate({**binding.model_dump(), "secret": value})
    except ValueError:
        raise OSError("Credential unavailable") from None


@asynccontextmanager
async def blob(
    config: AzureConfig, tenant: UUID, key: UUID
) -> AsyncIterator[BlobClient]:
    try:
        async with (
            asyncio.timeout(12),
            identity(config) as credential,
            BlobClient(
                account_url=f"https://{config.storage_account}.blob.core.windows.net",
                container_name="inputs",
                blob_name=f"{tenant.hex}/{key.hex}",
                credential=credential,
                retry_total=0,
            ) as client,
        ):
            yield client
    except Exception:
        raise OSError("Input object unavailable") from None


async def input_object(
    config: AzureConfig,
    tenant: UUID,
    key: UUID,
    size: int,
    digest: bytes,
    *,
    content: bytes | None = None,
) -> bytes:
    if not 0 <= size <= 1024 * 1024:
        raise OSError("Invalid input size")
    async with blob(config, tenant, key) as client:
        if content is not None:
            if len(content) != size or sha256(content).digest() != digest:
                raise OSError("Invalid input")
            await client.upload_blob(content, overwrite=False)
        stream = await client.download_blob(offset=0, length=size + 1)
        value = await stream.readall()
        if len(value) != size or sha256(value).digest() != digest:
            raise OSError("Input integrity check failed")
        return value
