from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from integrateiq.core.config import Settings
from integrateiq.main import create_app


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("APP_DEBUG", raising=False)
    monkeypatch.delenv("BROKER_BACKEND", raising=False)
    monkeypatch.delenv("SERVICE_BUS_NAMESPACE", raising=False)
    monkeypatch.delenv("SERVICE_BUS_QUEUE", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AUTH_BACKEND", raising=False)
    monkeypatch.delenv("LOCAL_AUTH_TOKENS", raising=False)
    monkeypatch.delenv("LOCAL_WEBHOOK_ENDPOINTS", raising=False)


def test_defaults_boot_without_external_services() -> None:
    app = create_app()
    assert app.debug is False
    with TestClient(app) as client:
        response = client.get("/health/live")
        assert response.status_code == 200
        assert response.json() == {"status": "alive"}


def test_readiness_failure_does_not_affect_liveness() -> None:
    with TestClient(create_app()) as client:
        with patch(
            "sqlalchemy.ext.asyncio.AsyncSession.execute",
            AsyncMock(side_effect=ConnectionRefusedError("internal failure")),
        ):
            response = client.get("/health/ready")
            assert response.status_code == 503
            assert response.json() == {
                "code": "unavailable",
                "message": "Database unavailable",
                "correlation_id": response.headers["X-Correlation-ID"],
            }
        assert client.get("/health/live").status_code == 200


def test_local_database_credentials_forbidden_in_production() -> None:
    with pytest.raises(ValidationError, match="Local database credentials"):
        create_app(Settings(app_env="production"))


@pytest.mark.parametrize("url", ["bad-url", "sqlite:///file", "postgresql://host/db"])
def test_invalid_database_url(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv("DATABASE_URL", url)
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        create_app()


def test_explicit_settings_are_isolated_between_apps() -> None:
    app = create_app(Settings(app_env="test", app_debug=True))
    assert app.debug is True
    assert create_app().debug is False


def test_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("APP_ENV=development\nAPP_DEBUG=true\n", encoding="utf-8")
    assert create_app().debug is True
    monkeypatch.setenv("APP_DEBUG", "false")
    assert create_app().debug is False


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_debug_is_rejected_outside_local_profiles(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", environment)
    monkeypatch.setenv("APP_DEBUG", "true")
    with pytest.raises(ValidationError, match="APP_DEBUG"):
        create_app()


@pytest.mark.parametrize(
    ("name", "value"), [("APP_ENV", "prodution"), ("APP_DEBUG", "bad")]
)
def test_invalid_settings_stop_startup(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        create_app()


def test_auth_is_opt_in() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/me", headers={"Authorization": "Bearer alex"})
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert response.json()["code"] == "authentication_required"


@pytest.mark.parametrize("profile", ["staging", "production"])
def test_local_auth_cannot_run_outside_development(
    profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", profile)
    monkeypatch.setenv("AUTH_BACKEND", "local_dev")
    monkeypatch.setenv("LOCAL_AUTH_TOKENS", '{"alex":"sample-value"}')
    with pytest.raises(ValidationError, match="Local authentication") as exc:
        create_app()
    assert "sample-value" not in str(exc.value)


@pytest.mark.parametrize(
    "tokens", ["{}", '{"a":""}', '{"a":"one two"}', '{"a":"same", "b":"same"}']
)
def test_invalid_local_credentials_rejected(
    tokens: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_AUTH_TOKENS", tokens)
    with pytest.raises(ValidationError):
        Settings(auth_backend="local_dev")
