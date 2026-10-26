"""RabbitMQ client: envelopes, publish, and a consumer with retry + DLQ."""

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import aio_pika
from aio_pika.abc import (
    AbstractExchange,
    AbstractIncomingMessage,
    AbstractRobustChannel,
    AbstractRobustConnection,
)
from pydantic import BaseModel

from cb_common.logging import get_logger, new_trace_id, trace_id_var

RETRY_EXCHANGE = "cb.retry"
RETRY_HEADER = "x-retry-count"
TRACE_HEADER = "x-trace-id"

log = get_logger(__name__)

Handler = Callable[["MessageEnvelope"], Awaitable[None]]


class MessageEnvelope(BaseModel):
    id: uuid.UUID
    trace_id: str
    type: str
    payload: dict[str, Any]
    created_at: datetime

    @classmethod
    def new(
        cls, type: str, payload: dict[str, Any], trace_id: str | None = None
    ) -> "MessageEnvelope":
        return cls(
            id=uuid.uuid4(),
            trace_id=trace_id or trace_id_var.get() or new_trace_id(),
            type=type,
            payload=payload,
            created_at=datetime.now(UTC),
        )


def _build_message(body: bytes, message_id: str, headers: dict[str, Any]) -> aio_pika.Message:
    return aio_pika.Message(
        body=body,
        content_type="application/json",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=message_id,
        headers=headers,
    )


def _retry_count(message: AbstractIncomingMessage) -> int:
    raw = (message.headers or {}).get(RETRY_HEADER, 0)
    if isinstance(raw, int | str):
        try:
            return max(int(raw), 0)
        except ValueError:
            return 0
    return 0


async def process_delivery(
    message: AbstractIncomingMessage,
    handler: Handler,
    retry_exchange: AbstractExchange,
    queue: str,
    max_retries: int,
) -> None:
    """Decide what to do with one delivery: ack, retry via cb.retry, or dead-letter."""
    try:
        envelope = MessageEnvelope.model_validate(json.loads(message.body))
    except ValueError:  # includes JSON and pydantic validation errors
        log.error("undecodable_message_dead_lettered", queue=queue)
        await message.nack(requeue=False)
        return

    token = trace_id_var.set(envelope.trace_id)
    try:
        try:
            await handler(envelope)
        except Exception as exc:
            count = _retry_count(message)
            if count >= max_retries:
                log.error(
                    "handler_failed_dead_lettered",
                    queue=queue,
                    message_id=str(envelope.id),
                    retries=count,
                    error_type=type(exc).__name__,
                )
                await message.nack(requeue=False)
                return
            next_count = count + 1
            log.warning(
                "handler_failed_retrying",
                queue=queue,
                message_id=str(envelope.id),
                attempt=next_count,
                error_type=type(exc).__name__,
            )
            headers = {**(message.headers or {}), RETRY_HEADER: next_count}
            retry = _build_message(message.body, message.message_id or str(envelope.id), headers)
            await retry_exchange.publish(retry, routing_key=f"{queue}.retry.{next_count}")
            await message.ack()
            return
        await message.ack()
    finally:
        trace_id_var.reset(token)


class QueueClient:
    def __init__(self, url: str, max_retries: int = 3) -> None:
        self._url = url
        self._max_retries = max_retries
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractRobustChannel | None = None
        self._retry_exchange: AbstractExchange | None = None

    async def connect(self) -> None:
        self._connection = await aio_pika.connect_robust(self._url)
        channel = await self._connection.channel()
        await channel.set_qos(prefetch_count=10)
        self._channel = channel
        self._retry_exchange = await channel.get_exchange(RETRY_EXCHANGE, ensure=False)

    async def close(self) -> None:
        if self._connection is not None:
            await self._connection.close()
        self._connection = self._channel = self._retry_exchange = None

    def _require(self) -> tuple[AbstractRobustChannel, AbstractExchange]:
        if self._channel is None or self._retry_exchange is None:
            raise RuntimeError("QueueClient is not connected; call connect() first")
        return self._channel, self._retry_exchange

    async def publish(
        self, queue: str, message: MessageEnvelope, trace_id: str | None = None
    ) -> None:
        channel, _ = self._require()
        headers = {TRACE_HEADER: trace_id or message.trace_id}
        msg = _build_message(message.model_dump_json().encode(), str(message.id), headers)
        await channel.default_exchange.publish(msg, routing_key=queue)

    async def consume(self, queue: str, handler: Handler) -> str:
        channel, retry_exchange = self._require()
        # Queues come from definitions.json: passive lookup only, never declare.
        q = await channel.declare_queue(queue, passive=True)

        async def on_message(message: AbstractIncomingMessage) -> None:
            await process_delivery(message, handler, retry_exchange, queue, self._max_retries)

        return await q.consume(on_message)

    async def cancel(self, queue: str, consumer_tag: str) -> None:
        """Stop deliveries to a consumer started with ``consume`` (unacked ones are redelivered)."""
        channel, _ = self._require()
        q = await channel.get_queue(queue, ensure=False)
        await q.cancel(consumer_tag)
