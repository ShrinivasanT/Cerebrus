"""Database access for the brain (connects as ``brain_worker``) and its advisory locks.

Three kinds of lock, all keyed by text through ``hashtextextended``:

* a per-document *transaction* lock, so two jobs for the same document never interleave;
* a per-source *session* lock (try-lock) so only one change poll per source runs at a time;
* the scheduler's leader lock (try-lock), held on a dedicated connection for as long as the
  scheduler leads.

Session-level locks belong to a connection, so they live on a connection checked out of the
engine for the whole time they are held and are released explicitly (or by dropping the
connection if that fails).
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from brain.settings import BrainSettings
from cb_common.db import create_engine, create_session_factory

LEADER_LOCK_KEY = "brain:scheduler:leader"


def make_engine(settings: BrainSettings) -> AsyncEngine:
    # Each in-flight upsert holds one connection (and its document lock) while it fetches and
    # embeds, so the pool is a little larger than the default.
    return create_engine(settings.database_url, pool_size=10, max_overflow=10)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(engine)


def document_lock_key(source_id: uuid.UUID, external_id: str) -> str:
    return f"doc:{source_id}:{external_id}"


def source_lock_key(source_id: uuid.UUID) -> str:
    return f"source:{source_id}"


async def lock_document(session: AsyncSession, source_id: uuid.UUID, external_id: str) -> None:
    """Take the per-document lock for the rest of the current transaction (blocks)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": document_lock_key(source_id, external_id)},
    )


async def _drop(conn: AsyncConnection) -> None:
    """Discard a connection instead of returning it to the pool (session locks die with it)."""
    with contextlib.suppress(Exception):
        await conn.invalidate()
    with contextlib.suppress(Exception):
        await conn.close()


class AdvisoryLock:
    """A session-level advisory lock with try-lock semantics, held on its own connection."""

    def __init__(self, engine: AsyncEngine, key: str) -> None:
        self._engine = engine
        self._key = key
        self._conn: AsyncConnection | None = None

    @property
    def held(self) -> bool:
        return self._conn is not None

    async def try_acquire(self) -> bool:
        """Take the lock if nobody holds it. Idempotent while held."""
        if self._conn is not None:
            return True
        conn = await self._engine.connect()
        try:
            got = await conn.scalar(
                text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": self._key}
            )
            await conn.commit()  # do not sit idle in a transaction while holding the lock
        except BaseException:
            await _drop(conn)
            raise
        if not got:
            await conn.close()
            return False
        self._conn = conn
        return True

    async def still_held(self) -> bool:
        """Probe the lock's connection; if it is gone the lock is gone too."""
        if self._conn is None:
            return False
        try:
            await self._conn.execute(text("SELECT 1"))
            await self._conn.commit()
        except Exception:
            conn, self._conn = self._conn, None
            await _drop(conn)
            return False
        return True

    async def release(self) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            await conn.execute(
                text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": self._key}
            )
            await conn.commit()
        except Exception:
            await _drop(conn)  # closing the physical connection releases the lock
            return
        await conn.close()


@asynccontextmanager
async def source_lock(engine: AsyncEngine, source_id: uuid.UUID) -> AsyncIterator[bool]:
    """Try to take the per-source lock; yields whether it was acquired."""
    lock = AdvisoryLock(engine, source_lock_key(source_id))
    got = await lock.try_acquire()
    try:
        yield got
    finally:
        if got:
            await lock.release()


def leader_lock(engine: AsyncEngine, key: str = LEADER_LOCK_KEY) -> AdvisoryLock:
    """The scheduler's leader lock (a different ``key`` lets tests avoid a running scheduler)."""
    return AdvisoryLock(engine, key)
