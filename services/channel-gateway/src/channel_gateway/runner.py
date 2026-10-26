"""The gateway runner: Telegram long-polling (or webhook registration) in, replies out.

Delivery is at-least-once: the polling offset only advances after a successful publish. Message
and reply text is user content and is never logged.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from cb_channels.telegram import IgnoreUpdate, TelegramApiError, TelegramClient
from cb_common.chat import (
    INBOUND_MESSAGES_QUEUE,
    OUTBOUND_REPLIES_QUEUE,
    Button,
    InboundChatMessage,
    inbound_envelope,
    parse_outbound,
)
from cb_common.logging import get_logger
from cb_common.queue import Handler, MessageEnvelope
from channel_gateway.settings import GatewaySettings

log = get_logger(__name__)

MAX_BACKOFF_SECONDS = 60.0
# Statuses that mean "this recipient cannot get the message": blocked bot (403), bad chat (400).
DROP_STATUSES = frozenset({400, 403})


class QueueLike(Protocol):
    async def publish(self, queue: str, message: MessageEnvelope) -> None: ...

    async def consume(self, queue: str, handler: Handler) -> str: ...

    async def cancel(self, queue: str, consumer_tag: str) -> None: ...


class GatewayAdapter(Protocol):
    def to_chat_message(self, update: Mapping[str, Any]) -> InboundChatMessage: ...

    def callback_query_id(self, update: Mapping[str, Any]) -> str | None: ...

    async def send_reply(
        self,
        conversation_ref: str,
        text: str,
        reply_to: str | None,
        buttons: list[list[Button]] | None = None,
    ) -> str | None: ...

    async def edit_message(
        self,
        conversation_ref: str,
        message_id: str,
        text: str,
        buttons: list[list[Button]] | None = None,
    ) -> None: ...

    async def answer_callback(self, callback_query_id: str) -> None: ...


def backoff_delay(attempt: int, retry_after: int | None = None) -> float:
    """Seconds to wait after the ``attempt``-th (1-based) consecutive failure."""
    if retry_after is not None and retry_after > 0:
        return float(retry_after)
    return float(min(2 ** max(attempt - 1, 0), MAX_BACKOFF_SECONDS))


class Runner:
    def __init__(
        self,
        settings: GatewaySettings,
        queue: QueueLike,
        client: TelegramClient,
        adapter: GatewayAdapter,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._queue = queue
        self._client = client
        self._adapter = adapter
        self._sleep = sleep
        self.offset: int | None = None
        self._consumer_tag: str | None = None
        self._poll_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        mode = self._settings.telegram_mode
        if mode == "polling":
            await self._client.delete_webhook()
        elif mode == "webhook":
            secret = self._settings.telegram_webhook_secret
            assert secret is not None
            await self._client.set_webhook(self._settings.webhook_url, secret.get_secret_value())
        elif mode == "off" and self._settings.telegram_bot_token is not None:
            # Switching Telegram off: stop Telegram pushing to us. Best effort.
            try:
                await self._client.delete_webhook()
            except Exception as exc:
                log.warning("telegram_delete_webhook_failed", error_type=type(exc).__name__)
        self._consumer_tag = await self._queue.consume(OUTBOUND_REPLIES_QUEUE, self.handle_outbound)
        if mode == "polling":
            self._poll_task = asyncio.create_task(self._poll_loop(), name="telegram-poll")
        log.info("channel_gateway_runner_started", mode=mode)

    async def stop(self) -> None:
        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None
        if self._consumer_tag is not None:
            with contextlib.suppress(Exception):
                await self._queue.cancel(OUTBOUND_REPLIES_QUEUE, self._consumer_tag)
            self._consumer_tag = None
        with contextlib.suppress(Exception):
            await self._client.aclose()

    async def _poll_loop(self) -> None:
        failures = 0
        while True:
            try:
                await self.poll_once()
                failures = 0
            except asyncio.CancelledError:
                raise
            except TelegramApiError as exc:
                failures += 1
                delay = backoff_delay(failures, exc.retry_after)
                log.warning("telegram_poll_failed", status=exc.status, retry_in=delay)
                await self._sleep(delay)
            except Exception as exc:
                failures += 1
                delay = backoff_delay(failures)
                log.warning("poll_failed", error_type=type(exc).__name__, retry_in=delay)
                await self._sleep(delay)

    async def poll_once(self) -> int:
        """One getUpdates round. Returns the number of messages published.

        Raises TelegramApiError from getUpdates, or the publish error: updates already published
        in this batch keep their advanced offset, the failing one does not.
        """
        updates = await self._client.get_updates(self.offset, self._settings.telegram_poll_timeout)
        published = 0
        for update in updates:
            update_id = update.get("update_id")
            if not isinstance(update_id, int):
                log.warning("telegram_update_invalid")
                continue
            try:
                msg = self._adapter.to_chat_message(update)
            except IgnoreUpdate:
                self.offset = update_id + 1
                continue
            except (ValueError, KeyError, TypeError):
                log.warning("telegram_update_invalid", update_id=update_id)
                self.offset = update_id + 1
                continue
            await self._queue.publish(INBOUND_MESSAGES_QUEUE, inbound_envelope(msg))
            self.offset = update_id + 1
            published += 1
            if msg.kind == "callback":
                await self._answer_callback(update)
            else:
                await self._typing(msg.conversation_ref)
        if updates:
            log.info("telegram_poll", updates=len(updates), published=published)
        return published

    async def _answer_callback(self, update: Mapping[str, Any]) -> None:
        """Stop the button's spinner. Best effort: the press is already published."""
        try:
            callback_id = self._adapter.callback_query_id(update)
            if callback_id is not None:
                await self._adapter.answer_callback(callback_id)
        except Exception as exc:
            status = exc.status if isinstance(exc, TelegramApiError) else None
            log.warning("telegram_callback_answer_failed", status=status)

    async def _typing(self, chat_id: str) -> None:
        try:
            await self._client.send_chat_action(chat_id, "typing")
        except Exception as exc:  # best effort only
            log.debug("typing_action_failed", error_type=type(exc).__name__)

    async def handle_outbound(self, envelope: MessageEnvelope) -> None:
        if self._settings.telegram_mode == "off":
            # Telegram is switched off: acknowledge and drop so the queue does not pile up.
            log.info("telegram_disabled_drop")
            return
        reply = parse_outbound(envelope)
        if reply is None:
            log.warning("outbound_unexpected_type", type=envelope.type)
            return
        if reply.channel != "telegram":
            log.warning("outbound_unsupported_channel", channel=reply.channel)
            return
        try:
            if reply.edit_message_id is not None:
                await self._adapter.edit_message(
                    reply.conversation_ref, reply.edit_message_id, reply.text, reply.buttons
                )
            else:
                await self._adapter.send_reply(
                    reply.conversation_ref, reply.text, reply.reply_to, reply.buttons
                )
        except TelegramApiError as exc:
            if exc.status in DROP_STATUSES:
                log.warning("telegram_send_dropped", status=exc.status)
                return
            # Retryable (429/5xx/network) and unexpected statuses go back to the queue.
            raise
        log.info("telegram_reply_sent", kind=reply.kind, edit=reply.edit_message_id is not None)
