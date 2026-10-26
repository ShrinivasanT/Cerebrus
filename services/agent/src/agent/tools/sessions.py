"""agent.tool_sessions: a user's Composio session id and the config it was created with.

``agent_service`` may UPDATE only ``session_id`` and ``config_hash`` on this table, so the
upsert touches nothing else. Each call is its own short transaction.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from cb_common.models.agent import ToolSession

SessionFactory = Callable[[], AbstractAsyncContextManager[Any]]


class SqlToolSessionStore:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._sessions = session_factory

    async def get(self, user_id: uuid.UUID) -> tuple[str, str] | None:
        """``(session_id, config_hash)`` or None."""
        stmt = select(ToolSession.session_id, ToolSession.config_hash).where(
            ToolSession.user_id == user_id
        )
        async with self._sessions() as session, session.begin():
            row = (await session.execute(stmt)).first()
        return None if row is None else (str(row.session_id), str(row.config_hash))

    async def put(self, user_id: uuid.UUID, session_id: str, config_hash: str) -> None:
        insert = pg_insert(ToolSession).values(
            user_id=user_id, session_id=session_id, config_hash=config_hash
        )
        stmt = insert.on_conflict_do_update(
            index_elements=[ToolSession.user_id],
            set_={
                "session_id": insert.excluded.session_id,
                "config_hash": insert.excluded.config_hash,
            },
        )
        async with self._sessions() as session, session.begin():
            await session.execute(stmt)


__all__ = ["SessionFactory", "SqlToolSessionStore"]
