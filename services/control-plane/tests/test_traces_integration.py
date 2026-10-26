"""Traces against the real obs.trace_spans table.

``control_plane`` may only SELECT and DELETE on obs.trace_spans, so rows are seeded through
TEST_SPAN_WRITER_DATABASE_URL (a role with INSERT, e.g. agent_service). Skipped when unset.
"""

import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from cb_common.db import create_engine, create_session_factory
from cb_common.models import User
from control_plane.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

_INSERT = text(
    """
    INSERT INTO obs.trace_spans
        (trace_id, span_id, parent_id, span, service, started_at, duration_ms, status,
         user_id, attrs)
    VALUES (:trace_id, :span_id, :parent_id, :span, :service, :started_at, :duration_ms,
            :status, :user_id, CAST(:attrs AS jsonb))
    """
)


@pytest.fixture
def settings(settings: ControlPlaneSettings) -> ControlPlaneSettings:
    obs_url = os.environ.get("TEST_OBS_DATABASE_URL")
    return settings.model_copy(update={"obs_database_url": obs_url})


@pytest.fixture
async def seed_trace(make_user):  # type: ignore[no-untyped-def]
    """Insert a three-span trace (root agent.message, child brain.search, child llm.answer)
    for a fresh user; returns ``(trace_id, user)``. Spans age out with retention."""
    url = os.environ.get("TEST_SPAN_WRITER_DATABASE_URL")
    if not url:
        pytest.skip("TEST_SPAN_WRITER_DATABASE_URL not set")
    engine = create_engine(url)
    factory = create_session_factory(engine)
    user, headers = await make_user(roles=["admin"])
    trace_id = "pytest-" + uuid.uuid4().hex
    now = datetime.now(UTC)
    rows = [
        ("r", None, "agent.message", "agent", 0, 250.0, "ok", {"outcome": "answered"}),
        ("s", "r", "brain.search", "agent", 10, 40.0, "ok", {"result_count": 3, "side": "client"}),
        ("l", "r", "llm.answer", "agent", 60, 150.0, "error", {"error": "timeout"}),
    ]
    async with factory() as session:
        for span_id, parent, name, service, offset, dur, status, attrs in rows:
            await session.execute(
                _INSERT,
                {
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "parent_id": parent,
                    "span": name,
                    "service": service,
                    "started_at": now + timedelta(milliseconds=offset),
                    "duration_ms": dur,
                    "status": status,
                    "user_id": user.id,
                    "attrs": json.dumps(attrs),
                },
            )
        await session.commit()
    await engine.dispose()
    return trace_id, user, headers


async def test_admin_only(client: httpx.AsyncClient) -> None:
    assert (await client.get("/admin/traces")).status_code == 401
    assert (await client.get("/admin/traces/x")).status_code == 401


async def test_list_filters_and_summary(
    client: httpx.AsyncClient, seed_trace: tuple[str, User, dict[str, str]]
) -> None:
    trace_id, user, headers = seed_trace
    resp = await client.get(
        "/admin/traces",
        params={"user_id": str(user.id), "root": "agent.message", "status": "ok"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [i["trace_id"] for i in items] == [trace_id]
    item = items[0]
    assert item["root_span"] == "agent.message" and item["span_count"] == 3
    assert item["outcome"] == "answered" and item["user_email"] == user.email
    assert datetime.fromisoformat(item["started_at"]).utcoffset() == timedelta(0)

    other = await client.get(
        "/admin/traces",
        params={"user_id": str(user.id), "root": "ingest.job"},
        headers=headers,
    )
    assert other.json()["items"] == []


async def test_paging(
    client: httpx.AsyncClient, seed_trace: tuple[str, User, dict[str, str]]
) -> None:
    _, user, headers = seed_trace
    page = await client.get(
        "/admin/traces",
        params={"user_id": str(user.id), "limit": 1, "offset": 1},
        headers=headers,
    )
    assert page.status_code == 200 and page.json()["items"] == []


async def test_detail(
    client: httpx.AsyncClient, seed_trace: tuple[str, User, dict[str, str]]
) -> None:
    trace_id, _, headers = seed_trace
    resp = await client.get(f"/admin/traces/{trace_id}", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [s["span_id"] for s in body["spans"]] == ["r", "s", "l"]
    assert body["spans"][1]["parent_id"] == "r" and body["spans"][1]["attrs"]["result_count"] == 3
    assert isinstance(body["llm_calls"], list)  # [] unless TEST_OBS_DATABASE_URL has matching calls
    assert (await client.get("/admin/traces/pytest-missing", headers=headers)).status_code == 404


async def test_detail_404_for_unknown(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    resp = await client.get("/admin/traces/pytest-" + uuid.uuid4().hex, headers=admin_headers)
    assert resp.status_code == 404
