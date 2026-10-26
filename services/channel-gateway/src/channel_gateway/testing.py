"""Test helpers: in-memory queue, a small fake Telegram client and adapter."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cb_channels.telegram import IgnoreUpdate, TelegramApiError
from cb_common.chat import Button, InboundChatMessage
from cb_common.queue import Handler, MessageEnvelope
from channel_gateway.settings import GatewaySettings


class FakeQueue:
    def __init__(self) -> None:
        self.published: list[tuple[str, MessageEnvelope]] = []
        self.handlers: dict[str, Handler] = {}
        self.cancelled: list[str] = []
        self.fail_publish = False

    async def publish(self, queue: str, message: MessageEnvelope) -> None:
        if self.fail_publish:
            raise RuntimeError("broker down")
        self.published.append((queue, message))

    async def consume(self, queue: str, handler: Handler) -> str:
        self.handlers[queue] = handler
        return f"tag-{queue}"

    async def cancel(self, queue: str, consumer_tag: str) -> None:
        self.cancelled.append(consumer_tag)


class StubTelegramClient:
    """Records calls; ``updates`` are served once, ``errors`` are raised by get_updates first."""

    def __init__(self) -> None:
        self.updates: list[dict[str, Any]] = []
        self.errors: list[TelegramApiError] = []
        self.get_updates_offsets: list[int | None] = []
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.send_error: TelegramApiError | None = None
        self.answer_error: TelegramApiError | None = None
        self.closed = False

    async def get_me(self) -> dict[str, Any]:
        return {"id": 1}

    async def get_updates(self, offset: int | None, poll_timeout: int) -> list[dict[str, Any]]:
        self.get_updates_offsets.append(offset)
        if self.errors:
            raise self.errors.pop(0)
        batch, self.updates = self.updates, []
        return batch

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_to: str | None,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("send_message", (chat_id, reply_to, reply_markup)))
        if self.send_error is not None:
            raise self.send_error
        return {"message_id": 1}

    async def edit_message_text(
        self,
        chat_id: str,
        message_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        self.calls.append(("edit_message_text", (chat_id, message_id, reply_markup)))
        if self.send_error is not None:
            raise self.send_error

    async def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        self.calls.append(("answer_callback_query", (callback_query_id,)))
        if self.answer_error is not None:
            raise self.answer_error

    async def send_chat_action(self, chat_id: str, action: str = "typing") -> None:
        self.calls.append(("send_chat_action", (chat_id, action)))

    async def set_webhook(self, url: str, secret_token: str) -> None:
        self.calls.append(("set_webhook", (url, secret_token)))

    async def delete_webhook(self) -> None:
        self.calls.append(("delete_webhook", ()))

    async def aclose(self) -> None:
        self.closed = True


class StubAdapter:
    """Minimal stand-in for TelegramAdapter: private text and callback updates only."""

    def __init__(self, client: StubTelegramClient | None = None) -> None:
        self.client = client

    def to_chat_message(self, update: Mapping[str, Any]) -> InboundChatMessage:
        cb = update.get("callback_query")
        if isinstance(cb, Mapping):
            return InboundChatMessage(
                channel="telegram",
                external_user_id=str(cb["from"]["id"]),
                conversation_ref=str(cb["message"]["chat"]["id"]),
                message_id=str(cb["message"]["message_id"]),
                text="",
                received_at=datetime.now(UTC),
                dedupe_key=f"telegram:{update['update_id']}",
                kind="callback",
                callback_data=str(cb["data"]),
            )
        msg = update.get("message")
        if not isinstance(msg, Mapping) or "text" not in msg:
            raise IgnoreUpdate
        return InboundChatMessage(
            channel="telegram",
            external_user_id=str(msg["from"]["id"]),
            conversation_ref=str(msg["chat"]["id"]),
            message_id=str(msg["message_id"]),
            text=str(msg["text"]),
            received_at=datetime.now(UTC),
            dedupe_key=f"telegram:{update['update_id']}",
        )

    @staticmethod
    def callback_query_id(update: Mapping[str, Any]) -> str | None:
        cb = update.get("callback_query")
        return str(cb["id"]) if isinstance(cb, Mapping) and "id" in cb else None

    async def send_reply(
        self,
        conversation_ref: str,
        text: str,
        reply_to: str | None,
        buttons: list[list[Button]] | None = None,
    ) -> str | None:
        assert self.client is not None
        markup = (
            {"inline_keyboard": [[b.model_dump() for b in row] for row in buttons]}
            if buttons
            else None
        )
        sent = await self.client.send_message(conversation_ref, text, reply_to, markup)
        return str(sent["message_id"])

    async def edit_message(
        self,
        conversation_ref: str,
        message_id: str,
        text: str,
        buttons: list[list[Button]] | None = None,
    ) -> None:
        assert self.client is not None
        markup = (
            {"inline_keyboard": [[b.model_dump() for b in row] for row in buttons]}
            if buttons
            else None
        )
        await self.client.edit_message_text(conversation_ref, message_id, text, markup)

    async def answer_callback(self, callback_query_id: str) -> None:
        assert self.client is not None
        await self.client.answer_callback_query(callback_query_id)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def make_settings(**overrides: object) -> GatewaySettings:
    values: dict[str, object] = {"rabbitmq_url": "amqp://u:p@127.0.0.1:1/", "app_env": "test"}
    values.update(overrides)
    return GatewaySettings(**values)  # type: ignore[arg-type]
