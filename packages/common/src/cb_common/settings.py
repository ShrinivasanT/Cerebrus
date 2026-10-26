"""Environment-driven settings that fail fast, naming every bad variable."""

from typing import Literal

from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


class SettingsError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


class CommonSettings(BaseSettings):
    """Settings shared by every service. Services subclass this."""

    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    database_url: str
    rabbitmq_url: str
    litellm_url: str = "http://llm-gateway:4000"


def load_settings[T: BaseSettings](cls: type[T]) -> T:
    """Instantiate ``cls`` from the environment or raise SettingsError.

    The message names env vars only, never their values.
    """
    try:
        return cls()
    except ValidationError as exc:
        missing: list[str] = []
        invalid: list[str] = []
        for err in exc.errors():
            name = str(err["loc"][0]).upper() if err["loc"] else "UNKNOWN"
            target = missing if err["type"] == "missing" else invalid
            if name not in target:
                target.append(name)
        parts: list[str] = []
        if missing:
            parts.append(f"Missing required environment variable(s): {', '.join(missing)}")
        if invalid:
            parts.append(f"Invalid environment variable(s): {', '.join(invalid)}")
        raise SettingsError("; ".join(parts)) from None
