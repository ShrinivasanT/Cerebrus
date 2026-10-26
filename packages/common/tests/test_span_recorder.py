"""SqlSpanRecorder with a fake session factory (no database)."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from cb_common.logging import trace_id_var
from cb_common.span_recorder import SqlSpanRecorder
from cb_common.spans import current_span_id


class FakeSession:
    def __init__(self, store: "FakeFactory") -> None:
        self.store = store
        self.pending: list[dict[str, Any]] = []

    async def execute(self, stmt: Any) -> None:
        if self.store.fail:
            raise RuntimeError("db down: secret-dsn")
        self.pending.append({k: v for k, v in stmt.compile().params.items()})

    async def commit(self) -> None:
        self.store.rows.extend(self.pending)
        self.store.commits += 1


class FakeFactory:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.commits = 0
        self.sessions = 0
        self.fail = False

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[FakeSession]:
        self.sessions += 1
        yield FakeSession(self)


def make() -> tuple[SqlSpanRecorder, FakeFactory]:
    factory = FakeFactory()
    return SqlSpanRecorder(factory, "agent"), factory  # type: ignore[arg-type]


async def test_writes_one_row_in_own_transaction() -> None:
    rec, db = make()
    uid = uuid.uuid4()
    token = trace_id_var.set("trace-1")
    try:
        async with rec.span("agent.message", user_id=uid, outcome="ok", junk="x") as s:
            s.set(cited=2, extra="dropped", tools_used=["no"], mime_type="x" * 100)
            assert db.rows == []
    finally:
        trace_id_var.reset(token)
    assert db.commits == 1 and db.sessions == 1
    row = db.rows[0]
    assert row["trace_id"] == "trace-1" and row["service"] == "agent"
    assert row["span"] == "agent.message" and row["status"] == "ok"
    assert row["parent_id"] is None and row["user_id"] == uid
    assert row["attrs"] == {"outcome": "ok", "cited": 2, "mime_type": "x" * 64}
    assert row["duration_ms"] >= 0 and row["started_at"].tzinfo is not None
    assert isinstance(row["id"], uuid.UUID)


async def test_creates_and_clears_trace_id_when_unset() -> None:
    rec, db = make()
    assert trace_id_var.get() is None
    async with rec.span("ingest.job", job_type="x"):
        inside = trace_id_var.get()
        assert inside
    assert trace_id_var.get() is None
    assert db.rows[0]["trace_id"] == inside


async def test_nesting_records_parent_and_restores() -> None:
    rec, db = make()
    assert current_span_id.get() is None
    async with rec.span("agent.message"):
        outer = current_span_id.get()
        async with rec.span("llm.plan"):
            assert current_span_id.get() != outer
        assert current_span_id.get() == outer
    assert current_span_id.get() is None
    inner_row, outer_row = db.rows
    assert inner_row["parent_id"] == outer_row["span_id"] == outer
    assert inner_row["trace_id"] == outer_row["trace_id"]


async def test_exception_marks_error_and_reraises() -> None:
    rec, db = make()
    with pytest.raises(ValueError, match="boom"):
        async with rec.span("tool.read", toolkit="github"):
            raise ValueError("boom")
    row = db.rows[0]
    assert row["status"] == "error" and row["attrs"]["error"] == "ValueError"
    assert "boom" not in str(row)


async def test_fail_sets_code() -> None:
    rec, db = make()
    async with rec.span("brain.search") as s:
        s.fail("http_503")
    assert db.rows[0]["status"] == "error" and db.rows[0]["attrs"]["error"] == "http_503"


async def test_write_failure_is_swallowed(capsys: pytest.CaptureFixture[str]) -> None:
    from cb_common.logging import configure_logging

    configure_logging("t")
    rec, db = make()
    db.fail = True
    async with rec.span("llm.answer"):
        pass
    out = capsys.readouterr().out
    assert "span_write_failed" in out and "RuntimeError" in out and "secret-dsn" not in out


async def test_unknown_span_name_not_written() -> None:
    rec, db = make()
    async with rec.span("made.up"):
        pass
    assert db.rows == []
