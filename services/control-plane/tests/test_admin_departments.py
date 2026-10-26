"""Admin department routes against a real Postgres."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from cb_common.models import AuditLog, Department, User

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
async def dept_names(app: FastAPI):  # type: ignore[no-untyped-def]
    names: list[str] = []
    yield names
    async with app.state.session_factory() as session:
        await session.execute(delete(Department).where(Department.name.in_(names)))
        await session.commit()


async def test_department_crud(
    client: httpx.AsyncClient,
    app: FastAPI,
    admin_headers: dict[str, str],
    dept_names: list[str],
) -> None:
    name = f"dept-{uuid.uuid4().hex[:8]}"
    dept_names.extend([name, name + "-b"])
    created = await client.post("/admin/departments", headers=admin_headers, json={"name": name})
    assert created.status_code == 201, created.text
    dept_id = created.json()["id"]
    assert await _audit_count(app, "department.create", dept_id) == 1

    dup = await client.post("/admin/departments", headers=admin_headers, json={"name": name})
    assert dup.status_code == 409
    blank = await client.post("/admin/departments", headers=admin_headers, json={"name": " "})
    assert blank.status_code == 422

    got = await client.get(f"/admin/departments/{dept_id}", headers=admin_headers)
    assert got.json()["name"] == name
    listing = await client.get("/admin/departments", headers=admin_headers)
    assert name in {d["name"] for d in listing.json()}

    other = await client.post(
        "/admin/departments", headers=admin_headers, json={"name": name + "-b"}
    )
    clash = await client.put(
        f"/admin/departments/{dept_id}", headers=admin_headers, json={"name": name + "-b"}
    )
    assert clash.status_code == 409
    renamed = await client.put(
        f"/admin/departments/{other.json()['id']}",
        headers=admin_headers,
        json={"name": name + "-c"},
    )
    assert renamed.status_code == 200
    dept_names.append(name + "-c")
    assert await _audit_count(app, "department.update", other.json()["id"]) == 1

    deleted = await client.delete(f"/admin/departments/{dept_id}", headers=admin_headers)
    assert deleted.status_code == 204
    assert await _audit_count(app, "department.delete", dept_id) == 1
    gone = await client.get(f"/admin/departments/{dept_id}", headers=admin_headers)
    assert gone.status_code == 404


_ID = uuid.UUID(int=1)
_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/admin/departments", None),
    ("GET", f"/admin/departments/{_ID}", None),
    ("POST", "/admin/departments", {"name": "nope"}),
    ("PUT", f"/admin/departments/{_ID}", {"name": "nope"}),
    ("DELETE", f"/admin/departments/{_ID}", None),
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
