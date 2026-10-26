"""Publishing ingestion jobs from the control plane.

``JobPublisher`` wraps ``cb_common.queue.QueueClient`` but connects lazily on the first publish,
so app startup (and every test that never publishes) does not need RabbitMQ. Routes depend on
``get_publisher``; tests override it with a recording fake.
"""

import asyncio
import uuid
from typing import Annotated, Protocol

from fastapi import Depends, Request

from cb_common.jobs import INGESTION_QUEUE, JobType, SourceJob, UserDriveJob, job_envelope
from cb_common.queue import QueueClient


class Publisher(Protocol):
    async def publish_source_job(self, job_type: JobType, source_id: uuid.UUID) -> None: ...

    async def publish_user_drive_job(self, job_type: JobType, user_id: uuid.UUID) -> None: ...


class JobPublisher:
    def __init__(self, rabbitmq_url: str) -> None:
        self._client = QueueClient(rabbitmq_url)
        self._connected = False
        self._lock = asyncio.Lock()

    async def _ensure_connected(self) -> None:
        async with self._lock:
            if not self._connected:
                await self._client.connect()
                self._connected = True

    async def publish_source_job(self, job_type: JobType, source_id: uuid.UUID) -> None:
        """Publish a ``SourceJob`` (backfill, reconcile, reclassify...) to the ingestion queue."""
        await self._ensure_connected()
        await self._client.publish(
            INGESTION_QUEUE, job_envelope(job_type, SourceJob(source_id=source_id))
        )

    async def publish_user_drive_job(self, job_type: JobType, user_id: uuid.UUID) -> None:
        """Publish a ``UserDriveJob`` (one connected user's own Drive: backfill, disconnect)."""
        await self._ensure_connected()
        await self._client.publish(
            INGESTION_QUEUE, job_envelope(job_type, UserDriveJob(user_id=user_id))
        )

    async def close(self) -> None:
        async with self._lock:
            if self._connected:
                await self._client.close()
                self._connected = False


def get_publisher(request: Request) -> Publisher:
    publisher: Publisher = request.app.state.publisher
    return publisher


PublisherDep = Annotated[Publisher, Depends(get_publisher)]
