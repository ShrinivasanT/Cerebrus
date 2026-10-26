"""Admin user routes against a real Postgres."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from cb_common.models import AuditLog, Department, Role, User, UserRole

pytestmark = pytest.mark.integration

PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "an entirely new passphrase"
MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]


def _email() -> str:
    return f"adm-{uuid.uuid4().hex[:12]}@test.example"


async def _audit_count(app: FastAPI, action: str, target_id: Any) -> int:
    async with app.state.session_factory() as session:
        stmt = (
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == action, AuditLog.target_id == str(target_id))
        )
        return int(await session.scalar(stmt) or 0)


@pytest.fixture
async def cleanup_users(app: FastAPI):  # type: ignore[no-untyped-def]
    emails: list[str] = []
    yield emails
    async with app.state.session_factory() as session:
        await session.execute(delete(User).where(User.email.in_(emails)))
        await session.commit()


@pytest.fixture
async def department(app: FastAPI):  # type: ignore[no-untyped-def]
    name = f"dept-{uuid.uuid4().hex[:8]}"
    async with app.state.session_factory() as session:
        session.add(Department(name=name))
        await session.commit()
    yield name
    async with app.state.session_factory() as session:
        await session.execute(delete(Department).where(Department.name == name))
        await session.commit()


async def test_create_user_happy_path(
    client: httpx.AsyncClient,
    app: FastAPI,
    admin_headers: dict[str, str],
    cleanup_users: list[str],
    department: str,
) -> None:
    email = _email().upper()
    cleanup_users.append(email.lower())
    resp = await client.post(
        "/admin/users",
        headers=admin_headers,
        json={
            "email": email,
            "name": "New Person",
            "password": NEW_PASSWORD,
            "roles": ["member"],
            "departments": [department],
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["email"] == email.lower()
    assert body["status"] == "active"
    assert body["auth_provider"] == "password"
    assert body["roles"] == ["member"]
    assert body["departments"] == [department]
    assert body["approved_by"] is not None
    assert NEW_PASSWORD not in resp.text and "password_hash" not in resp.text
    assert await _audit_count(app, "user.create", body["id"]) == 1
    async with app.state.session_factory() as session:
        row = await session.scalar(
            select(AuditLog).where(
                AuditLog.action == "user.create", AuditLog.target_id == body["id"]
            )
        )
        assert row is not None
        assert NEW_PASSWORD not in str(row.meta) and "password" not in row.meta

    # The new user can log in, and the password never shows up in reads either.
    login = await client.post("/auth/login", json={"email": email, "password": NEW_PASSWORD})
    assert login.status_code == 200
    got = await client.get(f"/admin/users/{body['id']}", headers=admin_headers)
    assert got.status_code == 200
    assert "password_hash" not in got.text
    listing = await client.get("/admin/users", headers=admin_headers, params={"limit": 200})
    assert listing.status_code == 200
    assert "password_hash" not in listing.text


async def test_create_user_validation_and_conflict(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    make_user: MakeUser,
    cleanup_users: list[str],
) -> None:
    existing, _ = await make_user()
    dup = await client.post(
        "/admin/users",
        headers=admin_headers,
        json={"email": existing.email.upper(), "password": NEW_PASSWORD},
    )
    assert dup.status_code == 409
    short = await client.post(
        "/admin/users", headers=admin_headers, json={"email": _email(), "password": "short"}
    )
    assert short.status_code == 422
    email = _email()
    cleanup_users.append(email)
    bad_role = await client.post(
        "/admin/users",
        headers=admin_headers,
        json={"email": email, "password": NEW_PASSWORD, "roles": ["no-such-role"]},
    )
    assert bad_role.status_code == 422
    bad_dept = await client.post(
        "/admin/users",
        headers=admin_headers,
        json={"email": email, "password": NEW_PASSWORD, "departments": ["no-such-dept"]},
    )
    assert bad_dept.status_code == 422
    unknown = await client.get(f"/admin/users/{uuid.uuid4()}", headers=admin_headers)
    assert unknown.status_code == 404


async def test_list_filter_and_paging(
    client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: MakeUser
) -> None:
    pending, _ = await make_user(status="pending")
    resp = await client.get("/admin/users", headers=admin_headers, params={"status": "pending"})
    assert resp.status_code == 200
    page = resp.json()
    assert {u["status"] for u in page["items"]} <= {"pending"}
    assert str(pending.id) in {u["id"] for u in page["items"]}
    one = await client.get("/admin/users", headers=admin_headers, params={"limit": 1})
    assert len(one.json()["items"]) == 1
    assert one.json()["total"] >= 2
    bad = await client.get("/admin/users", headers=admin_headers, params={"status": "bogus"})
    assert bad.status_code == 422


async def test_approve(
    client: httpx.AsyncClient, app: FastAPI, admin_headers: dict[str, str], make_user: MakeUser
) -> None:
    pending, _ = await make_user(status="pending")
    resp = await client.post(f"/admin/users/{pending.id}/approve", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "active"
    assert resp.json()["approved_by"] is not None
    assert resp.json()["approved_at"] is not None
    assert await _audit_count(app, "user.approve", pending.id) == 1
    again = await client.post(f"/admin/users/{pending.id}/approve", headers=admin_headers)
    assert again.status_code == 409
    missing = await client.post(f"/admin/users/{uuid.uuid4()}/approve", headers=admin_headers)
    assert missing.status_code == 404


async def test_disable_revokes_refresh_tokens(
    client: httpx.AsyncClient, app: FastAPI, admin_headers: dict[str, str], make_user: MakeUser
) -> None:
    user, _ = await make_user()
    login = await client.post("/auth/login", json={"email": user.email, "password": PASSWORD})
    refresh_token = login.json()["refresh_token"]
    resp = await client.post(f"/admin/users/{user.id}/disable", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "disabled"
    assert await _audit_count(app, "user.disable", user.id) == 1
    refreshed = await client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refreshed.status_code in (401, 403)


async def test_cannot_disable_self(client: httpx.AsyncClient, make_user: MakeUser) -> None:
    admin, headers = await make_user(roles=["admin"])
    resp = await client.post(f"/admin/users/{admin.id}/disable", headers=headers)
    assert resp.status_code == 400


async def test_set_roles_and_departments(
    client: httpx.AsyncClient,
    app: FastAPI,
    admin_headers: dict[str, str],
    make_user: MakeUser,
    department: str,
) -> None:
    user, _ = await make_user()
    resp = await client.put(
        f"/admin/users/{user.id}/roles", headers=admin_headers, json={"roles": ["member"]}
    )
    assert resp.status_code == 200
    assert resp.json()["roles"] == ["member"]
    assert await _audit_count(app, "user.roles.set", user.id) == 1
    cleared = await client.put(
        f"/admin/users/{user.id}/roles", headers=admin_headers, json={"roles": []}
    )
    assert cleared.json()["roles"] == []
    unknown = await client.put(
        f"/admin/users/{user.id}/roles", headers=admin_headers, json={"roles": ["nope"]}
    )
    assert unknown.status_code == 422

    resp = await client.put(
        f"/admin/users/{user.id}/departments",
        headers=admin_headers,
        json={"departments": [department]},
    )
    assert resp.status_code == 200
    assert resp.json()["departments"] == [department]
    assert await _audit_count(app, "user.departments.set", user.id) == 1
    unknown = await client.put(
        f"/admin/users/{user.id}/departments", headers=admin_headers, json={"departments": ["x"]}
    )
    assert unknown.status_code == 422
    missing = await client.put(
        f"/admin/users/{uuid.uuid4()}/roles", headers=admin_headers, json={"roles": []}
    )
    assert missing.status_code == 404


async def test_last_admin_cannot_lose_admin(
    client: httpx.AsyncClient, app: FastAPI, admin_headers: dict[str, str]
) -> None:
    async with app.state.session_factory() as session:
        admins = int(
            await session.scalar(
                select(func.count())
                .select_from(UserRole)
                .join(Role, Role.id == UserRole.role_id)
                .join(User, User.id == UserRole.user_id)
                .where(Role.name == "admin", User.status == "active")
            )
            or 0
        )
    if admins != 1:
        pytest.skip("needs exactly one active admin")
    me = await client.get("/me", headers=admin_headers)
    resp = await client.put(
        f"/admin/users/{me.json()['id']}/roles", headers=admin_headers, json={"roles": ["member"]}
    )
    assert resp.status_code == 400


async def test_second_admin_can_be_demoted(
    client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: MakeUser
) -> None:
    other, _ = await make_user(roles=["admin"])
    resp = await client.put(
        f"/admin/users/{other.id}/roles", headers=admin_headers, json={"roles": ["member"]}
    )
    assert resp.status_code == 200


_ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/admin/users", None),
    ("GET", f"/admin/users/{uuid.UUID(int=1)}", None),
    ("POST", "/admin/users", {"email": "x@test.example", "password": NEW_PASSWORD}),
    ("POST", f"/admin/users/{uuid.UUID(int=1)}/approve", None),
    ("POST", f"/admin/users/{uuid.UUID(int=1)}/disable", None),
    ("PUT", f"/admin/users/{uuid.UUID(int=1)}/roles", {"roles": []}),
    ("PUT", f"/admin/users/{uuid.UUID(int=1)}/departments", {"departments": []}),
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
    anon = await client.request(method, path, json=body)
    assert anon.status_code == 401
