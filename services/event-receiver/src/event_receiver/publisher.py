"""Queue publishing for the receiver: a small protocol and a lazily connected implementation."""

import asyncio
from typing import Protocol

from cb_common.jobs import INGESTION_QUEUE
from cb_common.logging import get_logger
from cb_common.queue import MessageEnvelope, QueueClient

log = get_logger(__name__)


class Publisher(Protocol):
    async def publish(self, envelope: MessageEnvelope, queue: str | None = None) -> None: ...

    async def close(self) -> None: ...


class QueuePublisher:
    """Publishes to ``ingestion_jobs``. Connects on first use; after a failure it drops the
    connection so the next publish reconnects (the failed request gets a 503 and Google retries)."""

    def __init__(self, url: str, queue: str = INGESTION_QUEUE) -> None:
        self._url = url
        self._queue = queue
        self._client: QueueClient | None = None
        self._lock = asyncio.Lock()

    async def publish(self, envelope: MessageEnvelope, queue: str | None = None) -> None:
        async with self._lock:
            try:
                if self._client is None:
                    client = QueueClient(self._url)
                    await client.connect()
                    self._client = client
                await self._client.publish(queue or self._queue, envelope)
            except Exception:
                await self._discard()
                raise

    async def _discard(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.close()
            except Exception as exc:
                log.warning("queue_close_failed", error_type=type(exc).__name__)

    async def close(self) -> None:
        async with self._lock:
            await self._discard()
