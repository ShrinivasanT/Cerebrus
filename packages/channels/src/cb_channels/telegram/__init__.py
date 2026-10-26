"""Telegram channel adapter (Bot API). Direct messages with text only."""

from cb_channels.telegram.adapter import (
    TelegramAdapter,
    split_message,
    to_reply_markup,
    verify_webhook,
)
from cb_channels.telegram.client import (
    ALLOWED_UPDATES,
    FakeTelegramClient,
    HttpTelegramClient,
    IgnoreUpdate,
    TelegramApiError,
    TelegramClient,
    read_outbox,
)

__all__ = [
    "ALLOWED_UPDATES",
    "FakeTelegramClient",
    "HttpTelegramClient",
    "IgnoreUpdate",
    "TelegramAdapter",
    "TelegramApiError",
    "TelegramClient",
    "read_outbox",
    "split_message",
    "to_reply_markup",
    "verify_webhook",
]
