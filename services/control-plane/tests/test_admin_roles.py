"""Admin role routes against a real Postgres."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from cb_common.models import AuditLog, Role, User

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


@pytest.fixture
async def role_names(app: FastAPI):  # type: ignore[no-untyped-def]
    names: list[str] = []
    yield names
    async with app.state.session_factory() as session:
        await session.execute(delete(Role).where(Role.name.in_(names)))
        await session.commit()


async def test_role_crud(
    client: httpx.AsyncClient,
    app: FastAPI,
    admin_headers: dict[str, str],
    role_names: list[str],
) -> None:
    name = f"role-{uuid.uuid4().hex[:8]}"
    role_names.extend([name, name + "-b"])
    created = await client.post(
        "/admin/roles", headers=admin_headers, json={"name": name, "description": "d"}
    )
    assert created.status_code == 201, created.text
    role_id = created.json()["id"]
    assert await _audit_count(app, "role.create", role_id) == 1

    dup = await client.post("/admin/roles", headers=admin_headers, json={"name": name})
    assert dup.status_code == 409

    assert (await client.get(f"/admin/roles/{role_id}", headers=admin_headers)).json()[
        "name"
    ] == name
    listing = await client.get("/admin/roles", headers=admin_headers)
    assert name in {r["name"] for r in listing.json()}

    updated = await client.put(
        f"/admin/roles/{role_id}", headers=admin_headers, json={"name": name + "-b"}
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == name + "-b"
    assert updated.json()["description"] == "d"
    assert await _audit_count(app, "role.update", role_id) == 1

    clash = await client.put(
        f"/admin/roles/{role_id}", headers=admin_headers, json={"name": "member"}
    )
    assert clash.status_code == 409

    deleted = await client.delete(f"/admin/roles/{role_id}", headers=admin_headers)
    assert deleted.status_code == 204
    assert await _audit_count(app, "role.delete", role_id) == 1
    assert (await client.get(f"/admin/roles/{role_id}", headers=admin_headers)).status_code == 404
    assert (
        await client.delete(f"/admin/roles/{role_id}", headers=admin_headers)
    ).status_code == 404


async def test_blank_name_rejected(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    resp = await client.post("/admin/roles", headers=admin_headers, json={"name": "   "})
    assert resp.status_code == 422


async def test_admin_role_is_protected(
    client: httpx.AsyncClient, app: FastAPI, admin_headers: dict[str, str]
) -> None:
    async with app.state.session_factory() as session:
        admin_id = await session.scalar(select(Role.id).where(Role.name == "admin"))
    assert (
        await client.delete(f"/admin/roles/{admin_id}", headers=admin_headers)
    ).status_code == 400
    renamed = await client.put(
        f"/admin/roles/{admin_id}", headers=admin_headers, json={"name": "root"}
    )
    assert renamed.status_code == 400


_ID = uuid.UUID(int=1)
_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/admin/roles", None),
    ("GET", f"/admin/roles/{_ID}", None),
    ("POST", "/admin/roles", {"name": "nope"}),
    ("PUT", f"/admin/roles/{_ID}", {"name": "nope"}),
    ("DELETE", f"/admin/roles/{_ID}", None),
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
