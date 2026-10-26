"""TelegramAdapter: Update -> InboundMessage / InboundChatMessage, and replies."""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar

from cb_channels.base import ChannelAdapter, InboundMessage
from cb_channels.telegram.client import IgnoreUpdate, TelegramClient
from cb_common.chat import MAX_CALLBACK_DATA, MAX_INBOUND_TEXT, Button, InboundChatMessage

TELEGRAM_MAX_MESSAGE = 4096
WEBHOOK_SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def to_reply_markup(buttons: list[list[Button]] | None) -> dict[str, Any] | None:
    """Inline keyboard for the Bot API: rows of ``{text, callback_data}`` or ``{text, url}``."""
    if not buttons:
        return None
    rows: list[list[dict[str, str]]] = []
    for row in buttons:
        out: list[dict[str, str]] = []
        for button in row:
            if button.url is not None:
                out.append({"text": button.text, "url": button.url})
            elif button.callback_data is not None:
                out.append({"text": button.text, "callback_data": button.callback_data})
        rows.append(out)
    return {"inline_keyboard": rows}


class TelegramAdapter(ChannelAdapter):
    """Track T implements.

    parse_incoming(update): accepts only ``update["message"]`` from a private chat with a
    ``text``; anything else (edited_message, channel_post, group/supergroup chats, media, bots,
    missing from) raises IgnoreUpdate. external_user_id = str(from.id), conversation_ref =
    str(chat.id), message_id = str(message_id), text truncated to MAX_INBOUND_TEXT, raw = update
    (must contain update_id).

    ``to_chat_message`` also accepts a ``callback_query`` (inline button press) from a human in a
    private chat, as ``kind="callback"``.
    """

    name: ClassVar[str] = "telegram"

    def __init__(
        self, config: Mapping[str, Any] | None = None, *, client: TelegramClient | None = None
    ) -> None:
        super().__init__(config)
        self.client = client

    def parse_incoming(self, raw: Mapping[str, Any]) -> InboundMessage:
        update_id = raw.get("update_id")
        message = raw.get("message")
        if not isinstance(update_id, int) or isinstance(update_id, bool):
            raise IgnoreUpdate("no update_id")
        if not isinstance(message, Mapping):
            raise IgnoreUpdate("not a message")
        chat = message.get("chat")
        if not isinstance(chat, Mapping) or chat.get("type") != "private":
            raise IgnoreUpdate("not a private chat")
        sender = message.get("from")
        if not isinstance(sender, Mapping) or sender.get("is_bot") or "id" not in sender:
            raise IgnoreUpdate("no human sender")
        text = message.get("text")
        if not isinstance(text, str) or not text:
            raise IgnoreUpdate("no text")
        if "id" not in chat or "message_id" not in message:
            raise IgnoreUpdate("malformed message")
        date = message.get("date")
        received_at = (
            datetime.fromtimestamp(date, UTC)
            if isinstance(date, int) and not isinstance(date, bool)
            else datetime.now(UTC)
        )
        return InboundMessage(
            channel=self.name,
            external_user_id=str(sender["id"]),
            conversation_ref=str(chat["id"]),
            message_id=str(message["message_id"]),
            text=text[:MAX_INBOUND_TEXT],
            received_at=received_at,
            raw=dict(raw),
        )

    def to_chat_message(self, update: Mapping[str, Any]) -> InboundChatMessage:
        """parse_incoming (or the callback_query path) + dedupe_key f"telegram:{update_id}".
        Raises IgnoreUpdate."""
        if "callback_query" in update:
            return self._callback_to_chat_message(update)
        msg = self.parse_incoming(update)
        return InboundChatMessage(
            channel=msg.channel,
            external_user_id=msg.external_user_id,
            conversation_ref=msg.conversation_ref,
            message_id=msg.message_id,
            text=msg.text,
            received_at=msg.received_at,
            dedupe_key=f"telegram:{update['update_id']}",
        )

    def _callback_to_chat_message(self, update: Mapping[str, Any]) -> InboundChatMessage:
        update_id = update.get("update_id")
        query = update.get("callback_query")
        if not isinstance(update_id, int) or isinstance(update_id, bool):
            raise IgnoreUpdate("no update_id")
        if not isinstance(query, Mapping) or not query.get("id"):
            raise IgnoreUpdate("not a callback query")
        sender = query.get("from")
        if not isinstance(sender, Mapping) or sender.get("is_bot") or "id" not in sender:
            raise IgnoreUpdate("no human sender")
        message = query.get("message")
        if not isinstance(message, Mapping):
            raise IgnoreUpdate("no message")
        chat = message.get("chat")
        if not isinstance(chat, Mapping) or chat.get("type") != "private" or "id" not in chat:
            raise IgnoreUpdate("not a private chat")
        message_id = message.get("message_id")
        if not isinstance(message_id, int) or isinstance(message_id, bool):
            raise IgnoreUpdate("no message id")
        data = query.get("data")
        if not isinstance(data, str) or not data or len(data.encode()) > MAX_CALLBACK_DATA:
            raise IgnoreUpdate("bad callback data")
        return InboundChatMessage(
            channel=self.name,
            external_user_id=str(sender["id"]),
            conversation_ref=str(chat["id"]),
            message_id=str(message_id),
            text="",
            received_at=datetime.now(UTC),
            dedupe_key=f"telegram:{update_id}",
            kind="callback",
            callback_data=data,
        )

    @staticmethod
    def callback_query_id(update: Mapping[str, Any]) -> str | None:
        """The callback query's id (to answer it), or None if the update is not a callback."""
        query = update.get("callback_query")
        if not isinstance(query, Mapping):
            return None
        query_id = query.get("id")
        return str(query_id) if query_id else None

    async def send_reply(
        self,
        conversation_ref: str,
        text: str,
        reply_to: str | None,
        buttons: list[list[Button]] | None = None,
    ) -> str | None:
        """Split with split_message; only the first part is sent as a reply and only the last
        carries the buttons. Returns the id of the last part sent. Requires client."""
        if self.client is None:
            raise RuntimeError("TelegramAdapter.send_reply requires a client")
        parts = split_message(text)
        markup = to_reply_markup(buttons)
        last_id: str | None = None
        for i, part in enumerate(parts):
            sent = await self.client.send_message(
                conversation_ref,
                part,
                reply_to if i == 0 else None,
                markup if i == len(parts) - 1 else None,
            )
            message_id = sent.get("message_id")
            last_id = str(message_id) if message_id is not None else None
        return last_id

    async def edit_message(
        self,
        conversation_ref: str,
        message_id: str,
        text: str,
        buttons: list[list[Button]] | None = None,
    ) -> None:
        """Edit an earlier bot message (text truncated to 4096; no buttons removes the keyboard)."""
        if self.client is None:
            raise RuntimeError("TelegramAdapter.edit_message requires a client")
        await self.client.edit_message_text(
            conversation_ref, message_id, text[:TELEGRAM_MAX_MESSAGE], to_reply_markup(buttons)
        )

    async def answer_callback(self, callback_query_id: str) -> None:
        """Acknowledge a button press (stops the client's loading spinner)."""
        if self.client is None:
            raise RuntimeError("TelegramAdapter.answer_callback requires a client")
        await self.client.answer_callback_query(callback_query_id)

    def external_user_id(self, msg: InboundMessage) -> str:
        return msg.external_user_id


def split_message(text: str, limit: int = TELEGRAM_MAX_MESSAGE) -> list[str]:
    """Split on paragraph, then line, then hard boundaries so every part is <= limit."""
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        window = rest[: limit + 1]
        for sep in ("\n\n", "\n"):
            idx = window.rfind(sep)
            if idx > 0:
                parts.append(rest[:idx])
                rest = rest[idx + len(sep) :]
                break
        else:
            parts.append(rest[:limit])
            rest = rest[limit:]
    if rest:
        parts.append(rest)
    return parts


def verify_webhook(headers: Mapping[str, str], secret: str) -> bool:
    """Constant-time compare of the secret header (case-insensitive name). False if secret empty."""
    if not secret:
        return False
    wanted = WEBHOOK_SECRET_HEADER.lower()
    for name, value in headers.items():
        if name.lower() == wanted:
            return hmac.compare_digest(value.encode(), secret.encode())
    return False
