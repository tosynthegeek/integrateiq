from typing import Literal, Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", hide_input_in_errors=True
    )

    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_debug: bool = False
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://integrateiq:localdev@127.0.0.1:55432/integrateiq"
    )

    @model_validator(mode="after")
    def validate_environment(self) -> Self:
        local = self.app_env in {"development", "test"}
        if self.app_debug and not local:
            raise ValueError("APP_DEBUG is allowed only in development and test")
        try:
            url = make_url(self.database_url.get_secret_value())
        except ArgumentError, ValueError:
            raise ValueError("Invalid DATABASE_URL") from None
        if url.drivername != "postgresql+asyncpg" or not url.database:
            raise ValueError("DATABASE_URL must specify a postgresql+asyncpg database")
        if not local and url.password == "localdev":
            raise ValueError("Local database credentials require development or test")
        return self
