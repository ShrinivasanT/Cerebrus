"""SqlToolSessionStore: SQL shape and short transactions, via a fake session."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

from sqlalchemy.dialects import postgresql

from agent.tools.sessions import SqlToolSessionStore

USER = uuid.uuid4()


class FakeResult:
    def __init__(self, row: Any) -> None:
        self._row = row

    def first(self) -> Any:
        return self._row


class FakeSession:
    def __init__(self, row: Any = None) -> None:
        self.row = row
        self.statements: list[Any] = []
        self.begun = 0

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        self.begun += 1
        yield

    async def execute(self, stmt: Any) -> FakeResult:
        self.statements.append(stmt)
        return FakeResult(self.row)


class Factory:
    def __init__(self, row: Any = None) -> None:
        self.sessions: list[FakeSession] = []
        self._row = row

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[FakeSession]:
        session = FakeSession(self._row)
        self.sessions.append(session)
        yield session


def sql(stmt: Any) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


async def test_get_returns_pair_or_none() -> None:
    row = SimpleNamespace(session_id="sess_1", config_hash="h1")
    factory = Factory(row)
    assert await SqlToolSessionStore(factory).get(USER) == ("sess_1", "h1")
    assert "tool_sessions" in sql(factory.sessions[0].statements[0])
    assert factory.sessions[0].begun == 1
    assert await SqlToolSessionStore(Factory(None)).get(USER) is None


async def test_put_upserts_only_grantable_columns_in_its_own_transaction() -> None:
    factory = Factory()
    store = SqlToolSessionStore(factory)
    await store.put(USER, "sess_2", "h2")
    await store.put(USER, "sess_3", "h3")
    assert len(factory.sessions) == 2 and all(s.begun == 1 for s in factory.sessions)
    text = sql(factory.sessions[0].statements[0])
    assert "ON CONFLICT (user_id) DO UPDATE" in text
    update = text.split("DO UPDATE SET", 1)[1]
    assert "session_id" in update and "config_hash" in update
    assert "created_at" not in update and "user_id" not in update
