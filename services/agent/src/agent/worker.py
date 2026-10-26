"""Queue worker: ``inbound_messages`` -> handler -> ``outbound_replies``, plus periodic purge."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from typing import Protocol

from agent.handler import MessageHandler, SessionFactory
from agent.stores import purge_old, purge_pending_actions
from cb_common.chat import (
    INBOUND_MESSAGES_QUEUE,
    OUTBOUND_REPLIES_QUEUE,
    OutboundReply,
    outbound_envelope,
    parse_inbound,
)
from cb_common.logging import get_logger
from cb_common.queue import Handler, MessageEnvelope

PURGE_INTERVAL_SECONDS = 600.0
PROCESSED_RETENTION_DAYS = 7

log = get_logger(__name__)


class Queue(Protocol):
    async def publish(self, queue: str, message: MessageEnvelope) -> None: ...

    async def consume(self, queue: str, handler: Handler) -> str: ...

    async def cancel(self, queue: str, consumer_tag: str) -> None: ...


class AgentWorker:
    def __init__(
        self,
        *,
        queue: Queue,
        handler: MessageHandler,
        session_factory: SessionFactory,
        history_ttl_hours: int = 24,
        purge_interval: float = PURGE_INTERVAL_SECONDS,
    ) -> None:
        self._queue = queue
        self._handler = handler
        self._sessions = session_factory
        self._ttl_hours = history_ttl_hours
        self._purge_interval = purge_interval
        self._tag: str | None = None
        self._purge_task: asyncio.Task[None] | None = None

    async def on_envelope(self, envelope: MessageEnvelope) -> None:
        """Raises on failure so the queue retries, then dead-letters."""
        msg = parse_inbound(envelope)
        if msg is None:
            log.warning("agent_unexpected_message_type", type=envelope.type)
            return

        async def publish(reply: OutboundReply) -> None:
            await self._queue.publish(OUTBOUND_REPLIES_QUEUE, outbound_envelope(reply))

        await self._handler.handle(msg, publish)

    async def purge_once(self) -> tuple[int, int]:
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            keys, turns = await purge_old(
                session,
                processed_before=now - timedelta(days=PROCESSED_RETENTION_DAYS),
                turns_before=now - timedelta(hours=self._ttl_hours),
            )
            expired, failed, deleted = await purge_pending_actions(session, now=now)
        log.info(
            "agent_purged",
            processed_messages=keys,
            turns=turns,
            actions_expired=expired,
            actions_failed=failed,
            actions_deleted=deleted,
        )
        return keys, turns

    async def _purge_loop(self) -> None:
        while True:
            await asyncio.sleep(self._purge_interval)
            try:
                await self.purge_once()
            except Exception as exc:
                log.warning("agent_purge_failed", error_type=type(exc).__name__)

    async def start(self) -> None:
        self._tag = await self._queue.consume(INBOUND_MESSAGES_QUEUE, self.on_envelope)
        self._purge_task = asyncio.create_task(self._purge_loop(), name="agent-purge")
        log.info("agent_worker_started", queue=INBOUND_MESSAGES_QUEUE)

    async def stop(self) -> None:
        if self._purge_task is not None:
            self._purge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._purge_task
            self._purge_task = None
        if self._tag is not None:
            with contextlib.suppress(Exception):
                await self._queue.cancel(INBOUND_MESSAGES_QUEUE, self._tag)
            self._tag = None
        log.info("agent_worker_stopped")
