"""SQL shape of the pending-action and audit stores, checked against a recording session."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.dialects import postgresql

from agent.ports import ToolCall
from agent.stores import SqlAuditStore, SqlPendingActionStore, purge_pending_actions


class _Result:
    def __init__(self, row: Any = None, rowcount: int = 0) -> None:
        self._row = row
        self.rowcount = rowcount

    def first(self) -> Any:
        return self._row

    def scalar_one(self) -> Any:
        return self._row


class _Session:
    def __init__(self, *results: _Result) -> None:
        self.statements: list[tuple[Any, Any]] = []
        self._results = list(results)

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        self.statements.append((stmt, params))
        return self._results.pop(0) if self._results else _Result()

    def sql(self, index: int = -1) -> str:
        stmt = self.statements[index][0]
        if isinstance(stmt, str) or not hasattr(stmt, "compile"):
            return str(stmt)
        return str(stmt.compile(dialect=postgresql.dialect()))


UID, AID = uuid.uuid4(), uuid.uuid4()


async def test_claim_is_one_atomic_update_with_every_binding() -> None:
    row = type(
        "Row",
        (),
        {
            "id": AID,
            "toolkit": "github",
            "tool_slug": "GITHUB_CREATE_AN_ISSUE",
            "arguments": {"title": "T"},
            "status": "executing",
            "expires_at": datetime.now(UTC),
        },
    )()
    session = _Session(_Result(row))
    store = SqlPendingActionStore(session)  # type: ignore[arg-type]
    claimed = await store.claim(
        AID, user_id=UID, channel="telegram", conversation_ref="1", decision="approve"
    )
    assert claimed is not None
    assert claimed.status == "executing"
    assert claimed.call == ToolCall(slug="GITHUB_CREATE_AN_ISSUE", arguments={"title": "T"})
    assert len(session.statements) == 1
    sql = session.sql()
    assert sql.startswith("UPDATE agent.pending_actions SET status=")
    for fragment in (
        "id =",
        "user_id =",
        "channel =",
        "conversation_ref =",
        "status =",
        "expires_at > now()",
        "RETURNING",
    ):
        assert fragment in sql
    assert "arguments=" not in sql  # approve keeps the arguments for the write


async def test_claim_reject_clears_arguments_and_none_when_no_row() -> None:
    session = _Session(_Result(None))
    store = SqlPendingActionStore(session)  # type: ignore[arg-type]
    assert (
        await store.claim(
            AID, user_id=UID, channel="telegram", conversation_ref="1", decision="reject"
        )
        is None
    )
    assert "arguments=" in session.sql()


async def test_finish_only_moves_executing_rows() -> None:
    session = _Session()
    await SqlPendingActionStore(session).finish(AID, ok=True)  # type: ignore[arg-type]
    sql = session.sql()
    assert "status =" in sql
    assert "arguments=" in sql


async def test_audit_calls_the_function_without_arguments() -> None:
    session = _Session()
    await SqlAuditStore(session).record_tool(  # type: ignore[arg-type]
        UID, "tool.execute", toolkit="github", slug="S", pending_id=AID, ok=True
    )
    stmt, params = session.statements[0]
    assert "control.record_tool_audit" in str(stmt)
    assert set(params) == {"u", "a", "t", "s", "p", "o"}


async def test_purge_pending_actions_statements() -> None:
    session = _Session(_Result(rowcount=2), _Result(rowcount=1), _Result(rowcount=5))
    now = datetime.now(UTC)
    assert await purge_pending_actions(session, now=now) == (2, 1, 5)  # type: ignore[arg-type]
    expire, stuck, delete = (session.sql(i) for i in range(3))
    assert expire.startswith("UPDATE agent.pending_actions") and "arguments=" in expire
    assert stuck.startswith("UPDATE agent.pending_actions") and "arguments=" in stuck
    assert delete.startswith("DELETE FROM agent.pending_actions")
    compiled = session.statements[1][0].compile(dialect=postgresql.dialect())
    assert now - timedelta(hours=1) in compiled.params.values()
