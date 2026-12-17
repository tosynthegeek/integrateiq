from pathlib import Path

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


def test_defaults_boot_without_external_services() -> None:
    app = create_app()
    assert app.debug is False
    with TestClient(app) as client:
        for path, status in [("/health/live", "alive"), ("/health/ready", "ready")]:
            response = client.get(path)
            assert response.status_code == 200
            assert response.json() == {"status": status}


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
