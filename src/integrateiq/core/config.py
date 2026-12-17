from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_debug: bool = False

    @model_validator(mode="after")
    def restrict_debug(self) -> Self:
        if self.app_debug and self.app_env not in {"development", "test"}:
            raise ValueError("APP_DEBUG is allowed only in development and test")
        return self
