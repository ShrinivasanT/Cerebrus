"""Admin Sources API: validation, audit rows, published jobs and 404s.

Uses the ``fake`` connector type and a recording publisher (no RabbitMQ).
"""

import uuid
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cb_common.jobs import JobType
from cb_common.models import AuditLog, Source, SourceSyncState

if TYPE_CHECKING:
    from conftest import RecordingPublisher

pytestmark = pytest.mark.integration
NAME = "pytest-source"
BACKFILL, RECLASSIFY, RECONCILE = (
    JobType.SOURCE_BACKFILL,
    JobType.SOURCE_RECLASSIFY,
    JobType.SOURCE_RECONCILE,
)


@pytest.fixture(autouse=True)
async def clean_sources(
    brain_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[None]:
    yield
    # control_plane has no DELETE on brain.sources; clean up as brain_worker (sync state cascades).
    async with brain_session_factory() as session:
        await session.execute(delete(Source).where(Source.name.like("pytest-%")))
        await session.commit()


async def _create(
    client: httpx.AsyncClient, headers: dict[str, str], **overrides: object
) -> httpx.Response:
    body: dict[str, object] = {
        "type": "fake",
        "name": NAME,
        "config": {"default_level": "internal"},
        **overrides,
    }
    return await client.post("/admin/sources", json=body, headers=headers)


async def _audit_actions(app: FastAPI, source_id: str) -> list[str]:
    async with app.state.session_factory() as session:
        rows = await session.scalars(
            select(AuditLog.action)
            .where(AuditLog.target_id == source_id)
            .order_by(AuditLog.created_at)
        )
        return list(rows)


async def test_create_disabled_by_default_publishes_nothing(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    app: FastAPI,
    publisher: "RecordingPublisher",
) -> None:
    resp = await _create(client, admin_headers)
    assert resp.status_code == 201
    src = resp.json()
    assert src["enabled"] is False and src["sync"] is None and src["type"] == "fake"
    assert publisher.jobs == []
    assert (await client.get(f"/admin/sources/{src['id']}", headers=admin_headers)).json() == src
    listed = (await client.get("/admin/sources", headers=admin_headers)).json()
    assert src["id"] in [s["id"] for s in listed]
    assert await _audit_actions(app, src["id"]) == ["source.create"]


async def test_create_enabled_publishes_backfill(
    client: httpx.AsyncClient, admin_headers: dict[str, str], publisher: "RecordingPublisher"
) -> None:
    resp = await _create(client, admin_headers, enabled=True)
    assert resp.status_code == 201
    assert publisher.jobs == [(BACKFILL, uuid.UUID(resp.json()["id"]))]


async def test_validation(
    client: httpx.AsyncClient, admin_headers: dict[str, str], publisher: "RecordingPublisher"
) -> None:
    bad = [
        {"type": "no-such-type"},
        {"name": ""},
        {"name": "   "},
        {"config": {"default_level": "no-such-level"}},
        {
            "config": {
                "default_level": "internal",
                "folder_rules": [{"folder_id": "a", "level": "x"}],
            }
        },
        {"config": {"default_level": 3}},
    ]
    for override in bad:
        resp = await _create(client, admin_headers, **override)
        assert resp.status_code == 422, override
    assert publisher.jobs == []
    unknown = await _create(client, admin_headers, type="no-such-type")
    assert unknown.json()["detail"] == "unknown source type"


async def test_sync_state_is_returned(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    brain_session_factory: async_sessionmaker[AsyncSession],
    publisher: "RecordingPublisher",
) -> None:
    sid = (await _create(client, admin_headers)).json()["id"]
    # Sync state is written by the brain worker; the control plane may only read it.
    async with brain_session_factory() as session:
        session.add(
            SourceSyncState(source_id=uuid.UUID(sid), cursor="secret-cursor", documents_indexed=7)
        )
        await session.commit()
    got = (await client.get(f"/admin/sources/{sid}", headers=admin_headers)).json()
    assert got["sync"]["documents_indexed"] == 7
    assert "cursor" not in got["sync"]


async def test_patch_jobs_and_audit(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    app: FastAPI,
    publisher: "RecordingPublisher",
) -> None:
    created = (await _create(client, admin_headers)).json()
    sid = created["id"]
    url = f"/admin/sources/{sid}"

    # A rename changes no jobs.
    assert (await client.patch(url, json={"name": "pytest-renamed"}, headers=admin_headers)).json()[
        "name"
    ] == "pytest-renamed"
    assert publisher.jobs == []

    # Changing the folder rules reclassifies.
    rules = {
        "default_level": "internal",
        "folder_rules": [{"folder_id": "fld_hr", "level": "confidential"}],
    }
    resp = await client.patch(url, json={"config": rules}, headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["config"] == rules
    assert publisher.jobs == [(RECLASSIFY, uuid.UUID(sid))]

    # Re-sending an identical config does not.
    await client.patch(url, json={"config": rules}, headers=admin_headers)
    assert len(publisher.jobs) == 1

    # Enabling backfills; enabling again does not.
    await client.patch(url, json={"enabled": True}, headers=admin_headers)
    await client.patch(url, json={"enabled": True}, headers=admin_headers)
    assert publisher.jobs[1:] == [(BACKFILL, uuid.UUID(sid))]

    # Invalid patches are rejected and change nothing.
    for patch in (
        {"name": ""},
        {"name": None},
        {"enabled": None},
        {"config": None},
        {"config": {"default_level": "nope"}},
        {"config": {"default_level": 1}},
    ):
        assert (await client.patch(url, json=patch, headers=admin_headers)).status_code == 422
    assert len(publisher.jobs) == 2
    assert (await client.get(url, headers=admin_headers)).json()["config"] == rules
    # Every accepted PATCH is audited, no-op ones included (5 above); rejected ones are not.
    assert await _audit_actions(app, sid) == ["source.create"] + ["source.update"] * 5


async def test_sync_and_reconcile_return_202(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    app: FastAPI,
    publisher: "RecordingPublisher",
) -> None:
    sid = (await _create(client, admin_headers)).json()["id"]
    sync = await client.post(f"/admin/sources/{sid}/sync", headers=admin_headers)
    assert sync.status_code == 202 and sync.json() == {"queued": "source.backfill"}
    rec = await client.post(f"/admin/sources/{sid}/reconcile", headers=admin_headers)
    assert rec.status_code == 202 and rec.json() == {"queued": "source.reconcile"}
    assert publisher.jobs == [(BACKFILL, uuid.UUID(sid)), (RECONCILE, uuid.UUID(sid))]
    assert await _audit_actions(app, sid) == ["source.create", "source.sync", "source.reconcile"]


async def test_publish_failure_is_503_and_keeps_the_change(
    client: httpx.AsyncClient, admin_headers: dict[str, str], publisher: "RecordingPublisher"
) -> None:
    publisher.fail = True
    resp = await _create(client, admin_headers, enabled=True)
    assert resp.status_code == 503 and resp.json()["detail"] == "queue unavailable"
    listed = (await client.get("/admin/sources", headers=admin_headers)).json()
    kept = [s for s in listed if s["name"] == NAME]
    assert len(kept) == 1 and kept[0]["enabled"] is True
    sync = await client.post(f"/admin/sources/{kept[0]['id']}/sync", headers=admin_headers)
    assert sync.status_code == 503


async def test_unknown_source_404(
    client: httpx.AsyncClient, admin_headers: dict[str, str], publisher: "RecordingPublisher"
) -> None:
    missing = f"/admin/sources/{uuid.uuid4()}"
    assert (await client.get(missing, headers=admin_headers)).status_code == 404
    assert (await client.patch(missing, json={}, headers=admin_headers)).status_code == 404
    assert (await client.post(f"{missing}/sync", headers=admin_headers)).status_code == 404
    assert (await client.post(f"{missing}/reconcile", headers=admin_headers)).status_code == 404
    assert publisher.jobs == []
