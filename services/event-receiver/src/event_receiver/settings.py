"""Event receiver settings: the common ones plus one webhook secret per push connector."""

from typing import Literal

from pydantic import SecretStr, field_validator

from cb_common.settings import CommonSettings, SettingsError, load_settings


class EventReceiverSettings(CommonSettings):
    # Shared with the brain, which derives each Drive channel's token from it. Blank means unset,
    # and then Drive notices are answered with 404 (the connector is not enabled here).
    google_drive_webhook_token: SecretStr | None = None

    # Telegram push is only served in `webhook` mode (other modes: channel-gateway).
    # These are the env fallback: the dashboard's telegram.* settings override them at runtime.
    telegram_mode: Literal["off", "fake", "polling", "webhook"] = "fake"
    telegram_webhook_secret: SecretStr | None = None

    @field_validator("google_drive_webhook_token", "telegram_webhook_secret", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def webhook_secrets(self) -> dict[str, str]:
        """Connector name -> webhook secret, only for connectors that have one configured."""
        secrets: dict[str, str] = {}
        if self.google_drive_webhook_token is not None:
            secrets["google_drive"] = self.google_drive_webhook_token.get_secret_value()
        return secrets


def load_event_receiver_settings() -> EventReceiverSettings:
    return load_settings(EventReceiverSettings)


__all__ = ["EventReceiverSettings", "SettingsError", "load_event_receiver_settings"]
