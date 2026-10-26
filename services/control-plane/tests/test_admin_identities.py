"""Admin identity routes against a real Postgres."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from cb_common.models import AuditLog, User

pytestmark = pytest.mark.integration

MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]


async def _audit_count(app: FastAPI, action: str, target_id: Any) -> int:
    async with app.state.session_factory() as session:
        stmt = (
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == action, AuditLog.target_id == str(target_id))
        )
        return int(await session.scalar(stmt) or 0)


async def test_identity_lifecycle(
    client: httpx.AsyncClient, app: FastAPI, admin_headers: dict[str, str], make_user: MakeUser
) -> None:
    user, _ = await make_user()
    ext = f"ext-{uuid.uuid4().hex}"
    payload = {"user_id": str(user.id), "provider": "slack", "external_id": ext}
    created = await client.post("/admin/identities", headers=admin_headers, json=payload)
    assert created.status_code == 201, created.text
    identity_id = created.json()["id"]
    assert await _audit_count(app, "identity.create", identity_id) == 1

    dup = await client.post("/admin/identities", headers=admin_headers, json=payload)
    assert dup.status_code == 409
    nouser = await client.post(
        "/admin/identities", headers=admin_headers, json={**payload, "user_id": str(uuid.uuid4())}
    )
    assert nouser.status_code == 404

    by_user = await client.get(
        "/admin/identities", headers=admin_headers, params={"user_id": str(user.id)}
    )
    assert [i["id"] for i in by_user.json()] == [identity_id]
    by_provider = await client.get(
        "/admin/identities", headers=admin_headers, params={"provider": "slack"}
    )
    assert identity_id in {i["id"] for i in by_provider.json()}
    other = await client.get(
        "/admin/identities",
        headers=admin_headers,
        params={"user_id": str(user.id), "provider": "teams"},
    )
    assert other.json() == []

    deleted = await client.delete(f"/admin/identities/{identity_id}", headers=admin_headers)
    assert deleted.status_code == 204
    assert await _audit_count(app, "identity.delete", identity_id) == 1
    again = await client.delete(f"/admin/identities/{identity_id}", headers=admin_headers)
    assert again.status_code == 404


_ID = uuid.UUID(int=1)
_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/admin/identities", None),
    (
        "POST",
        "/admin/identities",
        {"user_id": str(_ID), "provider": "slack", "external_id": "x"},
    ),
    ("DELETE", f"/admin/identities/{_ID}", None),
]


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
@pytest.mark.parametrize("user_status", ["active", "pending"])
async def test_non_admins_get_403(
    client: httpx.AsyncClient,
    make_user: MakeUser,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    user_status: str,
) -> None:
    _, headers = await make_user(status=user_status, roles=["member"])
    resp = await client.request(method, path, headers=headers, json=body)
    assert resp.status_code == 403
