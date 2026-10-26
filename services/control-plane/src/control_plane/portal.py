"""Shared helpers for the user portal (Phase 7): which providers are on, the Drive mode, and the
Telegram bot's public username (for "Open in Telegram" buttons).

Values are settings (DB value → env → default via ``config_service.effective_value``). The bot
username comes from the channel gateway (Telegram ``getMe``) and is cached here for a few
minutes; it is public, so it is the only thing this module fetches.
"""

import time
import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common import providers
from cb_common.logging import get_logger
from control_plane import config_service
from control_plane.security import SecretsCipher
from control_plane.settings import ControlPlaneSettings

log = get_logger(__name__)

BOT_CACHE_SECONDS = 300.0
BOT_TIMEOUT_SECONDS = 3.0


def drive_secret_name(user_id: uuid.UUID) -> str:
    """Vault name of a user's own Drive refresh token."""
    return f"user.{user_id}.drive_token"


async def enabled_providers(
    session: AsyncSession, cipher: SecretsCipher, settings: ControlPlaneSettings
) -> list[providers.Provider]:
    enabled = await config_service.effective_value(session, cipher, settings, "providers.enabled")
    names = set(enabled or [])
    return [p for p in providers.PROVIDERS if p.id in names]


async def drive_mode(
    session: AsyncSession, cipher: SecretsCipher, settings: ControlPlaneSettings
) -> str:
    return str(await config_service.effective_value(session, cipher, settings, "drive.mode"))


async def user_drive_enabled(
    session: AsyncSession, cipher: SecretsCipher, settings: ControlPlaneSettings
) -> bool:
    value = await config_service.effective_value(
        session, cipher, settings, "drive.user_connect_enabled"
    )
    return value is True


class _BotCache:
    def __init__(self) -> None:
        self.at = 0.0
        self.username: str | None = None


_bot = _BotCache()


async def telegram_bot_username(settings: ControlPlaneSettings) -> str | None:
    """The bot's username, or None when the gateway does not know it (fake mode, no token)."""
    now = time.monotonic()
    if _bot.at and now - _bot.at < BOT_CACHE_SECONDS:
        return _bot.username
    username: str | None = None
    try:
        async with httpx.AsyncClient(timeout=BOT_TIMEOUT_SECONDS) as client:
            resp = await client.get(f"{settings.channel_gateway_url.rstrip('/')}/internal/v1/bot")
        if resp.status_code == 200:
            value = resp.json().get("telegram", {}).get("username")
            username = value if isinstance(value, str) and value.isascii() and value else None
    except (httpx.HTTPError, ValueError) as exc:
        log.info("bot_username_unavailable", error=type(exc).__name__)
    _bot.at, _bot.username = now, username
    return username


__all__ = [
    "drive_mode",
    "drive_secret_name",
    "enabled_providers",
    "telegram_bot_username",
    "user_drive_enabled",
]
