"""Channel gateway settings. No database: the gateway only talks to RabbitMQ and Telegram.

The environment is the fallback. The ``telegram.*`` dashboard settings override it through
``effective_settings``; whether the result is usable is checked by ``check_telegram`` when it is
applied (an invalid combination falls back to mode ``off`` instead of stopping the service).
"""

from pathlib import Path
from typing import Literal

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from cb_common.config_client import ConfigApplyError
from cb_common.remote_config import ConfigSnapshot
from cb_common.settings import SettingsError

WEBHOOK_PATH = "/webhooks/telegram"


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    rabbitmq_url: str
    telegram_mode: Literal["off", "fake", "polling", "webhook"] = "fake"
    telegram_bot_token: SecretStr | None = None
    telegram_webhook_secret: SecretStr | None = None
    event_receiver_public_url: str | None = None
    fake_telegram_outbox: Path = Path("/var/lib/channel-gateway/fake-telegram-outbox.jsonl")
    telegram_poll_timeout: int = 25

    @field_validator(
        "telegram_bot_token",
        "telegram_webhook_secret",
        "event_receiver_public_url",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def webhook_url(self) -> str:
        assert self.event_receiver_public_url is not None
        return self.event_receiver_public_url.rstrip("/") + WEBHOOK_PATH


def _blank(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def effective_settings(base: GatewaySettings, snapshot: ConfigSnapshot) -> GatewaySettings:
    """``base`` (env) with the Telegram settings of ``snapshot`` applied."""
    mode = snapshot.get("telegram.mode")
    token = _blank(snapshot.get("telegram.bot_token"))
    secret = _blank(snapshot.get("telegram.webhook_secret"))
    return base.model_copy(
        update={
            "telegram_mode": mode if mode in ("off", "fake", "polling", "webhook") else "off",
            "telegram_bot_token": SecretStr(token) if token else None,
            "telegram_webhook_secret": SecretStr(secret) if secret else None,
            "event_receiver_public_url": _blank(snapshot.get("telegram.public_url")),
        }
    )


def check_telegram(settings: GatewaySettings) -> None:
    """Raise ConfigApplyError when the mode lacks what it needs. Messages hold codes only."""
    mode = settings.telegram_mode
    if mode in ("polling", "webhook") and settings.telegram_bot_token is None:
        raise ConfigApplyError("telegram_token_missing")
    if mode == "webhook":
        url = settings.event_receiver_public_url
        if url is None or not url.startswith("https://") or len(url) <= len("https://"):
            raise ConfigApplyError("telegram_webhook_url_missing")
        if settings.telegram_webhook_secret is None:
            raise ConfigApplyError("telegram_webhook_secret_missing")


def load_gateway_settings() -> GatewaySettings:
    """Instantiate from the environment or raise SettingsError naming env vars only."""
    try:
        return GatewaySettings()
    except ValidationError as exc:
        problems: list[str] = []
        for err in exc.errors():
            if err["loc"]:
                name = str(err["loc"][0]).upper()
                kind = "Missing" if err["type"] == "missing" else "Invalid"
                problems.append(f"{kind} environment variable: {name}")
            else:
                # Model-level check: our own message, which never contains values.
                problems.append(str(err["msg"]).removeprefix("Value error, "))
        raise SettingsError("; ".join(problems)) from None
