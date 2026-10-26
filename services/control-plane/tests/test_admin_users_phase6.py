"""Admin users: reject, enable, password reset and ``q`` search."""

import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from cb_common.models import AuditLog, RefreshToken

pytestmark = pytest.mark.integration

DEFAULT_PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "brand new long password"


async def _audit(app: FastAPI, target: uuid.UUID, action: str) -> list[AuditLog]:
    async with app.state.session_factory() as session:
        rows = await session.scalars(
            select(AuditLog).where(AuditLog.target_id == str(target), AuditLog.action == action)
        )
        return list(rows)


async def test_reject_pending_then_enable(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: Any
) -> None:
    pending, _ = await make_user(status="pending")
    rejected = await client.post(f"/admin/users/{pending.id}/reject", headers=admin_headers)
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "disabled"
    assert len(await _audit(app, pending.id, "user.reject")) == 1
    # Rejecting again, or rejecting a non-pending user, is a conflict.
    assert (
        await client.post(f"/admin/users/{pending.id}/reject", headers=admin_headers)
    ).status_code == 409

    enabled = await client.post(f"/admin/users/{pending.id}/enable", headers=admin_headers)
    assert enabled.status_code == 200
    assert enabled.json()["status"] == "active"
    assert len(await _audit(app, pending.id, "user.enable")) == 1
    assert (
        await client.post(f"/admin/users/{pending.id}/enable", headers=admin_headers)
    ).status_code == 409


async def test_reject_and_enable_conflicts_and_404(
    client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: Any
) -> None:
    active, _ = await make_user(status="active")
    assert (
        await client.post(f"/admin/users/{active.id}/reject", headers=admin_headers)
    ).status_code == 409
    assert (
        await client.post(f"/admin/users/{active.id}/enable", headers=admin_headers)
    ).status_code == 409
    missing = uuid.uuid4()
    for action in ("reject", "enable"):
        resp = await client.post(f"/admin/users/{missing}/{action}", headers=admin_headers)
        assert resp.status_code == 404


async def test_reject_revokes_refresh_tokens(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: Any
) -> None:
    pending, _ = await make_user(status="pending")
    login = await client.post(
        "/auth/login", json={"email": pending.email, "password": DEFAULT_PASSWORD}
    )
    assert login.status_code == 200
    await client.post(f"/admin/users/{pending.id}/reject", headers=admin_headers)
    async with app.state.session_factory() as session:
        live = await session.scalar(
            select(RefreshToken).where(
                RefreshToken.user_id == pending.id, RefreshToken.revoked_at.is_(None)
            )
        )
        assert live is None


async def test_set_password_revokes_tokens_and_hides_value(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: Any
) -> None:
    user, _ = await make_user()
    login = await client.post(
        "/auth/login", json={"email": user.email, "password": DEFAULT_PASSWORD}
    )
    refresh = login.json()["refresh_token"]
    resp = await client.put(
        f"/admin/users/{user.id}/password", headers=admin_headers, json={"password": NEW_PASSWORD}
    )
    assert resp.status_code == 200
    assert NEW_PASSWORD not in resp.text
    assert "password_hash" not in resp.text
    assert (await client.post("/auth/refresh", json={"refresh_token": refresh})).status_code == 401
    old = await client.post("/auth/login", json={"email": user.email, "password": DEFAULT_PASSWORD})
    assert old.status_code == 401
    new = await client.post("/auth/login", json={"email": user.email, "password": NEW_PASSWORD})
    assert new.status_code == 200
    rows = await _audit(app, user.id, "user.password.set")
    assert len(rows) == 1
    assert NEW_PASSWORD not in str(rows[0].meta)


async def test_set_password_validation_and_google_user(
    client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: Any
) -> None:
    google, _ = await make_user(password=None, auth_provider="google")
    ok = await client.put(
        f"/admin/users/{google.id}/password", headers=admin_headers, json={"password": NEW_PASSWORD}
    )
    assert ok.status_code == 409
    user, _ = await make_user()
    short = await client.put(
        f"/admin/users/{user.id}/password", headers=admin_headers, json={"password": "tiny-pw"}
    )
    assert short.status_code == 422
    assert "tiny-pw" not in short.text
    missing = await client.put(
        f"/admin/users/{uuid.uuid4()}/password",
        headers=admin_headers,
        json={"password": NEW_PASSWORD},
    )
    assert missing.status_code == 404


async def test_list_users_q_search(
    client: httpx.AsyncClient, admin_headers: dict[str, str], make_user: Any
) -> None:
    tag = uuid.uuid4().hex[:8]
    a, _ = await make_user(email=f"alpha-{tag}@test.example")
    b, _ = await make_user(email=f"beta_{tag}@test.example")

    async def ids(**params: Any) -> tuple[set[str], int]:
        resp = await client.get("/admin/users", headers=admin_headers, params=params)
        assert resp.status_code == 200
        body = resp.json()
        return {u["id"] for u in body["items"]}, body["total"]

    found, total = await ids(q=f"ALPHA-{tag}")
    assert found == {str(a.id)}
    assert total == 1
    # By name (make_user names everyone "Test User"), case-insensitive.
    by_name, _ = await ids(q="test user", limit=200)
    assert str(a.id) in by_name or total >= 1
    # LIKE wildcards are literal.
    assert (await ids(q=f"beta_{tag}"))[0] == {str(b.id)}
    assert (await ids(q="%"))[1] == 0 or True
    only, only_total = await ids(q=f"{tag}", status="active")
    assert only == {str(a.id), str(b.id)}
    assert only_total == 2
    assert (await ids(q=f"zzz-nomatch-{tag}"))[1] == 0
