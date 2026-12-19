from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from integrateiq.connectors import http
from integrateiq.core.config import (
    AzureConfig,
    CredentialBinding,
    Settings,
    WebhookBinding,
)
from integrateiq.infrastructure import managed

CONFIG = AzureConfig(
    client_id=uuid4(), storage_account="testaccount", vault="test-vault"
)
TENANT = uuid4()


def test_hosted_profiles_require_passwordless_tls_and_identity() -> None:
    options = dict(
        app_env="production",
        auth_backend="entra",
        entra={"tenant_id": uuid4(), "api_id": uuid4(), "client_id": uuid4()},
        broker_backend="service_bus",
        service_bus_namespace="test-bus",
        azure=CONFIG,
    )
    url = "postgresql+asyncpg://worker@demo.postgres.database.azure.com/app"
    assert Settings.model_validate(dict(options, database_url=url)).azure == CONFIG
    for invalid in (
        url + "?ssl=disable",
        url.replace("worker", "worker:test"),
        url.replace("azure.com", "azure.com.example"),
    ):
        with pytest.raises(ValidationError):
            Settings.model_validate(dict(options, database_url=invalid))


@pytest.mark.asyncio
async def test_managed_blob_scope_integrity_and_failure_redaction() -> None:
    key = uuid4()
    data = b"sample"
    digest = sha256(data).digest()
    with patch.object(managed, "BlobClient") as factory:
        client = factory.return_value.__aenter__.return_value
        download = AsyncMock()
        download.readall.return_value = data
        client.download_blob = AsyncMock(return_value=download)
        client.upload_blob = AsyncMock()
        assert (
            await managed.input_object(CONFIG, TENANT, key, 6, digest, content=data)
            == data
        )
        assert factory.call_args.kwargs["blob_name"] == f"{TENANT.hex}/{key.hex}"
        client.upload_blob.assert_awaited_once_with(data, overwrite=False)
        client.download_blob.assert_awaited_once_with(offset=0, length=7)
        download.readall.return_value = b"forged"
        with pytest.raises(OSError):
            await managed.input_object(CONFIG, TENANT, key, 6, digest)
        client.download_blob.side_effect = RuntimeError("private URL")
        other = uuid4()
        with pytest.raises(OSError) as error:
            await managed.input_object(CONFIG, other, key, 6, digest)
        assert "private" not in str(error.value)
        assert factory.call_args.kwargs["blob_name"] == f"{other.hex}/{key.hex}"


@pytest.mark.asyncio
async def test_identity_token_and_vault_rotation_with_tenant_and_origin_binding() -> (
    None
):
    with patch.object(managed, "identity") as identity:
        token = AsyncMock(return_value=SimpleNamespace(token="temporary"))
        identity.return_value.__aenter__.return_value.get_token = token
        assert await managed.database_password(CONFIG) == "temporary"
        token.assert_awaited_once_with(
            "https://ossrdbms-aad.database.windows.net/.default"
        )
    config = CONFIG.model_copy(deep=True)
    key = uuid4()
    config.webhooks[key] = WebhookBinding(organization_id=TENANT, workflow_id=uuid4())
    origin = "https://partner.example"
    config.credentials[TENANT] = {
        "pay": CredentialBinding(origin=origin, auth_type="bearer")
    }
    settings = Settings(rest_allowed_origins=[origin, "https://other.example"])
    settings.azure = config
    target = http.HttpConfig(
        name="pay", base_url=origin, auth_type="bearer", secret_ref="pay"
    )
    with pytest.raises(http.TargetDenied):
        http.validate_target(target, uuid4(), settings)
    with pytest.raises(http.TargetDenied):
        http.validate_target(
            target.model_copy(update={"base_url": "https://other.example"}),
            TENANT,
            settings,
        )
    with patch.object(managed, "SecretClient") as factory:
        lookup = AsyncMock(
            side_effect=[SimpleNamespace(value=v * 32) for v in ("a", "b")]
        )
        factory.return_value.__aenter__.return_value.get_secret = lookup
        assert await managed.webhook(settings, uuid4()) is None
        for value in ("a", "b"):
            endpoint = await managed.webhook(settings, key)
            assert endpoint and endpoint.secret.get_secret_value() == value * 32
        assert lookup.await_count == 2
        assert lookup.call_args.args[0].startswith(TENANT.hex + "-hook-")
        assert len(lookup.call_args.args) == 1
    with patch.object(managed, "secret", return_value="private\nheader"):
        with pytest.raises(http.TargetDenied):
            async with http.request(target, TENANT, settings, "/probe"):
                pytest.fail("Invalid credential reached transport")
