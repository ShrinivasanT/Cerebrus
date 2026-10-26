"""Trace spans in the database: SqlSpanRecorder as agent_service, constraints and grants."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from cb_common.logging import trace_id_var

from .conftest import require_urls

pytestmark = pytest.mark.integration

INSERT = (
    "INSERT INTO obs.trace_spans (trace_id, span_id, span, service, started_at, duration_ms, "
    "status, attrs) VALUES (:t, :s, 'agent.message', 'agent', now(), 1.5, 'ok', "
    "CAST(:a AS jsonb))"
)


async def test_recorder_inserts_nested_spans_as_agent_service(
    agent_factory: async_sessionmaker[AsyncSession], super_engine: AsyncEngine, span_cleanup: str
) -> None:
    from cb_common.span_recorder import SqlSpanRecorder

    rec = SqlSpanRecorder(agent_factory, "agent")
    token = trace_id_var.set(span_cleanup)
    try:
        async with rec.span("agent.message", outcome="answered") as root:
            root.set(cited=2, text_that_is_not_allowed="leak")
            async with rec.span("llm.plan", rounds=1):
                pass
    finally:
        trace_id_var.reset(token)

    async with super_engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT span, span_id, parent_id, service, status, attrs "
                    "FROM obs.trace_spans WHERE trace_id = :t ORDER BY started_at"
                ),
                {"t": span_cleanup},
            )
        ).all()
    by_name = {r.span: r for r in rows}
    assert set(by_name) == {"agent.message", "llm.plan"}
    root_row, child = by_name["agent.message"], by_name["llm.plan"]
    assert root_row.parent_id is None and child.parent_id == root_row.span_id
    assert root_row.service == "agent" and root_row.status == "ok"
    assert root_row.attrs == {"outcome": "answered", "cited": 2}
    assert child.attrs == {"rounds": 1}


async def test_an_escaping_exception_marks_the_span_error(
    agent_factory: async_sessionmaker[AsyncSession], super_engine: AsyncEngine, span_cleanup: str
) -> None:
    from cb_common.span_recorder import SqlSpanRecorder

    rec = SqlSpanRecorder(agent_factory, "agent")
    token = trace_id_var.set(span_cleanup)
    try:
        with pytest.raises(RuntimeError):
            async with rec.span("agent.message"):
                raise RuntimeError("boom")
    finally:
        trace_id_var.reset(token)
    async with super_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT status, attrs FROM obs.trace_spans WHERE trace_id = :t"),
                {"t": span_cleanup},
            )
        ).one()
    assert row.status == "error" and row.attrs.get("error") == "RuntimeError"


async def test_database_rejects_nested_attrs(
    agent_factory: async_sessionmaker[AsyncSession], span_cleanup: str
) -> None:
    async with agent_factory() as session:
        await session.execute(text(INSERT), {"t": span_cleanup, "s": "ok1", "a": '{"n": 1}'})
        await session.commit()
    for bad in ('{"nested": {"a": 1}}', '{"list": [1, 2]}', '{"long": "' + "x" * 65 + '"}'):
        async with agent_factory() as session:
            with pytest.raises(DBAPIError):
                await session.execute(text(INSERT), {"t": span_cleanup, "s": "bad", "a": bad})
                await session.commit()


async def test_agent_service_cannot_select_spans(
    agent_factory: async_sessionmaker[AsyncSession], span_cleanup: str
) -> None:
    async with agent_factory() as session:
        await session.execute(text(INSERT), {"t": span_cleanup, "s": "s1", "a": "{}"})
        await session.commit()
    async with agent_factory() as session:
        with pytest.raises(DBAPIError):
            await session.execute(text("SELECT count(*) FROM obs.trace_spans"))


async def test_obs_reader_boundaries() -> None:
    from cb_common.db import create_engine

    url = require_urls("TEST_OBS_DATABASE_URL")["TEST_OBS_DATABASE_URL"]
    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text('SELECT 1 FROM public."LiteLLM_SpendLogs" LIMIT 1'))
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT request_id FROM cb_obs.spend_logs LIMIT 1"))
            rows.all()  # may be empty; the point is that the view is readable
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError):
                await conn.execute(text('SELECT 1 FROM public."LiteLLM_VerificationToken" LIMIT 1'))
    finally:
        await engine.dispose()
