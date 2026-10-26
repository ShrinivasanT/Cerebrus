"""Auth, dependency and bootstrap behaviour against a real Postgres."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select, update

from cb_common.models import AuditLog, RefreshToken, User
from control_plane.bootstrap import ensure_bootstrap_admin
from control_plane.security import create_access_token, hash_refresh_token
from control_plane.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

# Mirrors conftest.py (tests are collected with importlib mode, so conftest isn't importable).
DEFAULT_PASSWORD = "correct horse battery staple"
TEST_DOMAIN = "corp.test"
MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]


def unique_email() -> str:
    return f"u-{uuid.uuid4().hex[:12]}@test.example"


async def _login(client: httpx.AsyncClient, email: str, password: str) -> httpx.Response:
    return await client.post("/auth/login", json={"email": email, "password": password})


async def test_login_success_and_me(client: httpx.AsyncClient, make_user: MakeUser) -> None:
    user, _ = await make_user(roles=["member"])
    resp = await _login(client, user.email, DEFAULT_PASSWORD)
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 15 * 60
    me = await client.get("/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    assert me.json()["email"] == user.email
    assert me.json()["roles"] == ["member"]
    assert "password_hash" not in me.json()


async def test_login_email_is_case_insensitive(
    client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user, _ = await make_user()
    assert (await _login(client, user.email.upper(), DEFAULT_PASSWORD)).status_code == 200


async def test_login_failures_are_indistinguishable(
    client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user, _ = await make_user()
    google_only, _ = await make_user(password=None, auth_provider="google")
    responses = [
        await _login(client, user.email, "wrong password!"),
        await _login(client, unique_email(), "whatever password"),
        await _login(client, google_only.email, "whatever password"),
    ]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1
    assert responses[0].json() == {"detail": "invalid credentials"}


async def test_disabled_user_cannot_log_in(client: httpx.AsyncClient, make_user: MakeUser) -> None:
    user, _ = await make_user(status="disabled")
    assert (await _login(client, user.email, DEFAULT_PASSWORD)).status_code == 403
    assert (await _login(client, user.email, "wrong password!")).status_code == 401


async def test_pending_user_can_log_in(client: httpx.AsyncClient, make_user: MakeUser) -> None:
    user, _ = await make_user(status="pending")
    assert (await _login(client, user.email, DEFAULT_PASSWORD)).status_code == 200


async def test_login_rate_limited_per_email(client: httpx.AsyncClient, make_user: MakeUser) -> None:
    user, _ = await make_user()
    codes = [(await _login(client, user.email, "wrong password!")).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    # case-insensitive: same bucket
    assert (await _login(client, user.email.upper(), DEFAULT_PASSWORD)).status_code == 429


async def test_login_rate_limited_per_ip(client: httpx.AsyncClient) -> None:
    codes = [
        (await _login(client, unique_email(), "wrong password!")).status_code for _ in range(11)
    ]
    assert codes[:10] == [401] * 10
    assert codes[10] == 429


async def test_refresh_rotates_and_detects_reuse(
    client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user, _ = await make_user()
    first = (await _login(client, user.email, DEFAULT_PASSWORD)).json()
    second_resp = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert second_resp.status_code == 200
    second = second_resp.json()
    assert second["refresh_token"] != first["refresh_token"]

    # Replaying the rotated-out token revokes the whole family, including the new token.
    reuse = await client.post("/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert reuse.status_code == 401
    after = await client.post("/auth/refresh", json={"refresh_token": second["refresh_token"]})
    assert after.status_code == 401


async def test_refresh_unknown_and_expired(
    app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    assert (await client.post("/auth/refresh", json={"refresh_token": "nope"})).status_code == 401
    user, _ = await make_user()
    pair = (await _login(client, user.email, DEFAULT_PASSWORD)).json()
    async with app.state.session_factory() as session:
        await session.execute(
            update(RefreshToken)
            .where(RefreshToken.token_hash == hash_refresh_token(pair["refresh_token"]))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    resp = await client.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    assert resp.status_code == 401


async def test_logout_revokes_refresh_token(
    app: FastAPI, client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    user, _ = await make_user()
    pair = (await _login(client, user.email, DEFAULT_PASSWORD)).json()
    out = await client.post("/auth/logout", json={"refresh_token": pair["refresh_token"]})
    assert out.status_code == 204
    resp = await client.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]})
    assert resp.status_code == 401
    async with app.state.session_factory() as session:
        actions = (
            await session.scalars(select(AuditLog.action).where(AuditLog.actor_user_id == user.id))
        ).all()
    assert "auth.login" in actions
    assert "auth.logout" in actions


async def test_missing_invalid_and_expired_access_tokens(
    client: httpx.AsyncClient, make_user: MakeUser, settings: ControlPlaneSettings
) -> None:
    user, _ = await make_user()
    secret = settings.jwt_secret.get_secret_value()
    expired = create_access_token(user.id, secret, now=datetime.now(UTC) - timedelta(hours=1))
    ghost = create_access_token(uuid.uuid4(), secret)
    forged = create_access_token(user.id, "some-other-secret")
    assert (await client.get("/me")).status_code == 401
    for token in ("garbage", expired, ghost, forged):
        resp = await client.get("/me", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 401, token


async def test_pending_user_blocked_except_me(
    client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    _, headers = await make_user(status="pending", roles=["admin"])
    assert (await client.get("/me", headers=headers)).status_code == 200
    assert (await client.get("/_test/member", headers=headers)).status_code == 403
    assert (await client.get("/_test/admin", headers=headers)).status_code == 403


async def test_disabled_user_token_only_reaches_me(
    client: httpx.AsyncClient, make_user: MakeUser
) -> None:
    _, headers = await make_user(status="disabled")
    assert (await client.get("/me", headers=headers)).json()["status"] == "disabled"
    assert (await client.get("/_test/member", headers=headers)).status_code == 403


async def test_member_is_not_admin(client: httpx.AsyncClient, make_user: MakeUser) -> None:
    _, member = await make_user(roles=["member"])
    _, admin = await make_user(roles=["admin"])
    assert (await client.get("/_test/member", headers=member)).status_code == 200
    assert (await client.get("/_test/admin", headers=member)).status_code == 403
    assert (await client.get("/_test/admin", headers=admin)).status_code == 200


async def test_bootstrap_admin_can_log_in(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    me = (await client.get("/me", headers=admin_headers)).json()
    assert me["roles"] == ["admin"]
    assert (await client.get("/_test/admin", headers=admin_headers)).status_code == 200


async def test_bootstrap_is_idempotent(app: FastAPI, settings: ControlPlaneSettings) -> None:
    factory = app.state.session_factory
    email = settings.bootstrap_admin_email
    async with factory() as session:
        before = await session.scalar(select(User.password_hash).where(User.email == email))
    created = await ensure_bootstrap_admin(factory, email=email, password="a-different-password")
    assert created is False
    async with factory() as session:
        count = await session.scalar(
            select(func.count()).select_from(User).where(User.email == email)
        )
        after = await session.scalar(select(User.password_hash).where(User.email == email))
    assert count == 1
    assert before == after


async def test_bootstrap_creates_admin_once(app: FastAPI) -> None:
    factory = app.state.session_factory
    email = unique_email()
    try:
        assert (
            await ensure_bootstrap_admin(factory, email=email, password="twelve-chars-ok") is True
        )
        assert (
            await ensure_bootstrap_admin(factory, email=email, password="twelve-chars-ok") is False
        )
        async with factory() as session:
            audits = await session.scalar(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.action == "bootstrap.admin_created",
                    AuditLog.meta["email"].astext == email,
                )
            )
        assert audits == 1
    finally:
        async with factory() as session:
            await session.execute(delete(User).where(User.email == email))
            await session.commit()


# Google sign-in (redirect + session cookie, Phase 6) is covered by test_google_redirect.py.
