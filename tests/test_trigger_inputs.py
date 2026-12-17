import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from integrateiq.core.config import Settings
from integrateiq.infrastructure.payloads import read_input, save_input
from integrateiq.modules.triggers.inputs import decode, encode


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b'{"event":{"id":1,"id":2}}',
        b'{"amount":NaN}',
        b'{"amount":1.5}',
        b'{"amount":1e999}',
        b'{"items":' + b"[" * 32 + b"]" * 32 + b"}",
        b'{"invalid":"\xff"}',
    ],
)
def test_reject_invalid_input(raw: bytes) -> None:
    with pytest.raises(ValueError):
        decode(raw)


def test_stable_digest_input() -> None:
    first = decode(b'{"b":1, "a":{"z":true,"k":null}}')
    assert encode(first) == b'{"a":{"k":null,"z":true},"b":1}'
    assert encode({"a": True}) != encode({"a": 1})


def test_local_payload_is_tenant_scoped_and_verified(tmp_path: Path) -> None:
    tenant, key = uuid4(), uuid4()
    data = b'{"a":1}'
    digest = sha256(data).digest()
    save_input(tmp_path, tenant, key, data, digest)
    with pytest.raises(FileExistsError):
        save_input(tmp_path, tenant, key, b"changed", digest)
    with pytest.raises(FileNotFoundError):
        read_input(tmp_path, uuid4(), key, len(data), digest)
    assert read_input(tmp_path, tenant, key, len(data), digest) == data
    for changed in (b'{"a":2}', data + b" ", data[:-1]):
        (tmp_path / tenant.hex / key.hex).write_bytes(changed)
        with pytest.raises(OSError, match="integrity"):
            read_input(tmp_path, tenant, key, len(data), digest)


def test_webhook_settings_are_local_and_redacted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AUTH_BACKEND", "disabled")
    monkeypatch.setenv("LOCAL_AUTH_TOKENS", "{}")
    endpoint = uuid4()
    secret = "synthetic-webhook-secret-for-tests"
    registration = {
        "organization_id": str(uuid4()),
        "workflow_id": str(uuid4()),
        "secret": secret,
    }
    monkeypatch.setenv(
        "LOCAL_WEBHOOK_ENDPOINTS", json.dumps({str(endpoint): registration})
    )
    settings = Settings(app_env="test")
    assert endpoint in settings.local_webhook_endpoints
    assert secret not in repr(settings)
    with pytest.raises(ValidationError, match="Local webhooks"):
        Settings(app_env="production")
    registration["secret"] = "short"
    monkeypatch.setenv(
        "LOCAL_WEBHOOK_ENDPOINTS", json.dumps({str(endpoint): registration})
    )
    with pytest.raises(ValidationError):
        Settings(app_env="test")
