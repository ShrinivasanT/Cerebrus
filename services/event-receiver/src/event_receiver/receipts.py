"""Webhook receipt storage: dedupe of push notices by (channel, message number)."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.db import create_engine, create_session_factory
from cb_common.health import db_check


class ReceiptTx(Protocol):
    async def insert(self, channel_id: str, message_number: int) -> bool:
        """Record a receipt. True if it is new, False if it was already recorded."""
        ...


class ReceiptStore(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[ReceiptTx]:
        """Commit on a clean exit, roll back if the block raises."""
        ...

    async def ping(self) -> None: ...

    async def close(self) -> None: ...


_INSERT = text(
    "INSERT INTO brain.webhook_receipts (channel_id, message_number) "
    "VALUES (:channel_id, :message_number) ON CONFLICT DO NOTHING RETURNING channel_id"
)


class _PostgresTx:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, channel_id: str, message_number: int) -> bool:
        result = await self._session.execute(
            _INSERT, {"channel_id": channel_id, "message_number": message_number}
        )
        return result.first() is not None


class PostgresReceiptStore:
    """``brain.webhook_receipts`` through the ``event_receiver`` role (insert-only)."""

    def __init__(self, database_url: str) -> None:
        self._engine = create_engine(database_url)
        self._sessions = create_session_factory(self._engine)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[ReceiptTx]:
        async with self._sessions() as session:
            yield _PostgresTx(session)
            await session.commit()

    async def ping(self) -> None:
        await db_check(self._engine)()

    async def close(self) -> None:
        await self._engine.dispose()
