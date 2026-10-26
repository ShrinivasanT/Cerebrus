"""Audit listing: filters, paging, ordering, read-only."""

import secrets as pysecrets
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from cb_common.models import AuditLog, User
from control_plane.audit import record_audit

pytestmark = pytest.mark.integration
MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]


async def _seed(app: FastAPI, action: str, count: int, target_type: str) -> uuid.UUID:
    """Insert `count` rows (append-only table: they stay) with a unique actor-less marker target."""
    marker = uuid.uuid4()
    async with app.state.session_factory() as session:
        for i in range(count):
            await record_audit(
                session,
                actor_id=None,
                action=action,
                target_type=target_type,
                target_id=f"{marker}-{i}",
            )
            await session.flush()
        await session.commit()
    return marker


async def test_filters_paging_and_order(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    action = "pytest.audit." + pysecrets.token_hex(4)
    before = datetime.now(UTC) - timedelta(seconds=5)
    await _seed(app, action, 5, "pytest-target")

    resp = await client.get("/admin/audit", params={"action": action}, headers=admin_headers)
    body = resp.json()
    assert len(body["items"]) == 5 and body["limit"] == 50 and body["offset"] == 0
    stamps = [i["created_at"] for i in body["items"]]
    assert stamps == sorted(stamps, reverse=True)
    assert set(body["items"][0]) >= {"id", "actor_user_id", "action", "metadata", "created_at"}

    p1 = await client.get(
        "/admin/audit", params={"action": action, "limit": 2, "offset": 0}, headers=admin_headers
    )
    p3 = await client.get(
        "/admin/audit", params={"action": action, "limit": 2, "offset": 4}, headers=admin_headers
    )
    assert [i["id"] for i in p1.json()["items"]] == [i["id"] for i in body["items"][:2]]
    assert [i["id"] for i in p3.json()["items"]] == [body["items"][4]["id"]]

    target = body["items"][0]["target_id"]
    one = await client.get("/admin/audit", params={"target_id": target}, headers=admin_headers)
    assert [i["target_id"] for i in one.json()["items"]] == [target]
    by_type = await client.get(
        "/admin/audit",
        params={"target_type": "pytest-target", "action": action},
        headers=admin_headers,
    )
    assert len(by_type.json()["items"]) == 5

    since = await client.get(
        "/admin/audit",
        params={"action": action, "since": before.isoformat()},
        headers=admin_headers,
    )
    assert len(since.json()["items"]) == 5
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    none = await client.get(
        "/admin/audit", params={"action": action, "since": future}, headers=admin_headers
    )
    assert none.json()["items"] == []
    until = await client.get(
        "/admin/audit",
        params={"action": action, "until": before.isoformat()},
        headers=admin_headers,
    )
    assert until.json()["items"] == []

    nobody = await client.get(
        "/admin/audit", params={"actor_user_id": str(uuid.uuid4())}, headers=admin_headers
    )
    assert nobody.json()["items"] == []


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"offset": -1}])
async def test_bad_paging_rejected(
    client: httpx.AsyncClient, admin_headers: dict[str, str], params: dict[str, int]
) -> None:
    assert (
        await client.get("/admin/audit", params=params, headers=admin_headers)
    ).status_code == 422


async def test_reads_do_not_write_audit(
    client: httpx.AsyncClient, make_user: MakeUser, app: FastAPI
) -> None:
    # A dedicated admin, so rows written concurrently by other tests don't affect the count.
    admin, headers = await make_user(roles=["admin"])

    async def count() -> int:
        async with app.state.session_factory() as session:
            stmt = (
                select(func.count()).select_from(AuditLog).where(AuditLog.actor_user_id == admin.id)
            )
            return int(await session.scalar(stmt) or 0)

    assert (await client.get("/admin/audit", headers=headers)).status_code == 200
    assert (await client.get("/admin/secrets", headers=headers)).status_code == 200
    assert await count() == 0
