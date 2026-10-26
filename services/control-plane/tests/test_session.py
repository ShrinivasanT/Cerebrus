"""Cookie session endpoints: CSRF header, cookie attributes, rotation and reuse detection."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Response
from sqlalchemy import select

from cb_common.models import AuditLog, RefreshToken, User
from control_plane.auth_service import clear_refresh_cookie, set_refresh_cookie
from control_plane.deps import get_session
from control_plane.main import create_app
from control_plane.settings import ControlPlaneSettings

DEFAULT_PASSWORD = "correct horse battery staple"
CSRF = {"X-CB-Client": "dashboard"}
PATHS = ("/auth/session/login", "/auth/session/refresh", "/auth/session/logout")


def _cookie(resp: httpx.Response) -> str:
    """The raw Set-Cookie header of the cb_refresh cookie."""
    for value in resp.headers.get_list("set-cookie"):
        if value.startswith("cb_refresh="):
            return value
    raise AssertionError("no cb_refresh cookie")


def _token(set_cookie: str) -> str:
    return set_cookie.split(";", 1)[0].split("=", 1)[1]


def _with(token: str) -> dict[str, str]:
    return {**CSRF, "Cookie": f"cb_refresh={token}"}


# --- unit ------------------------------------------------------------------------------------


@pytest.fixture
async def unit_client(unit_settings: ControlPlaneSettings) -> AsyncIterator[httpx.AsyncClient]:
    application = create_app(unit_settings)

    async def no_session() -> AsyncIterator[None]:
        yield None

    application.dependency_overrides[get_session] = no_session
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("headers", [{}, {"X-CB-Client": "other"}])
async def test_csrf_header_required(
    unit_client: httpx.AsyncClient, path: str, headers: dict[str, str]
) -> None:
    resp = await unit_client.post(
        path, headers=headers, json={"email": "a@b.test", "password": "x"}
    )
    assert resp.status_code == 403
    assert "set-cookie" not in resp.headers


async def test_refresh_without_cookie_is_401_and_clears_cookie(
    unit_client: httpx.AsyncClient,
) -> None:
    resp = await unit_client.post("/auth/session/refresh", headers=CSRF)
    assert resp.status_code == 401
    cookie = _cookie(resp)
    assert 'cb_refresh=""' in cookie or "cb_refresh=;" in cookie
    assert "Max-Age=0" in cookie
    assert "Path=/api/auth/session" in cookie


def test_cookie_attributes(unit_settings: ControlPlaneSettings) -> None:
    response = Response()
    set_refresh_cookie(response, "tok", unit_settings)
    cookie = response.headers["set-cookie"]
    assert "cb_refresh=tok" in cookie
    assert "HttpOnly" in cookie
    assert "samesite=strict" in cookie.lower()
    assert "Path=/api/auth/session" in cookie
    assert f"Max-Age={14 * 24 * 3600}" in cookie
    assert "Secure" not in cookie  # http dashboard_url


def test_cookie_secure_for_https_dashboard(unit_settings: ControlPlaneSettings) -> None:
    settings = unit_settings.model_copy(update={"dashboard_url": "https://dash.example"})
    response = Response()
    set_refresh_cookie(response, "tok", settings)
    assert "Secure" in response.headers["set-cookie"]
    cleared = Response()
    clear_refresh_cookie(cleared, settings)
    assert "Secure" in cleared.headers["set-cookie"]
    assert "Max-Age=0" in cleared.headers["set-cookie"]


# --- integration -----------------------------------------------------------------------------

integration = pytest.mark.integration


async def _login(client: httpx.AsyncClient, email: str, password: str = DEFAULT_PASSWORD) -> Any:
    return await client.post(
        "/auth/session/login", headers=CSRF, json={"email": email, "password": password}
    )


@integration
async def test_login_sets_cookie_and_returns_session(
    client: httpx.AsyncClient, make_user: Any, app: FastAPI
) -> None:
    user, _ = await make_user(roles=["member"])
    resp = await _login(client, user.email)
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 15 * 60
    assert body["user"]["email"] == user.email
    assert "refresh_token" not in body
    cookie = _cookie(resp)
    assert "HttpOnly" in cookie
    assert "samesite=strict" in cookie.lower()
    assert "Path=/api/auth/session" in cookie
    assert "Max-Age=" in cookie
    me = await client.get("/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    async with app.state.session_factory() as session:
        row = await session.scalar(
            select(AuditLog).where(
                AuditLog.actor_user_id == user.id, AuditLog.action == "auth.login"
            )
        )
        assert row is not None
        assert row.meta == {"via": "session"}


@integration
async def test_login_failures(client: httpx.AsyncClient, make_user: Any) -> None:
    user, _ = await make_user()
    disabled, _ = await make_user(status="disabled")
    assert (await _login(client, user.email, "wrong password!")).status_code == 401
    assert (await _login(client, disabled.email)).status_code == 403
    assert (await _login(client, "nobody@test.example")).status_code == 401


@integration
async def test_refresh_rotates_and_replay_revokes_family(
    client: httpx.AsyncClient, make_user: Any, app: FastAPI
) -> None:
    user, _ = await make_user()
    first = _token(_cookie(await _login(client, user.email)))
    rotated = await client.post("/auth/session/refresh", headers=_with(first))
    assert rotated.status_code == 200
    second = _token(_cookie(rotated))
    assert second != first
    assert rotated.json()["user"]["email"] == user.email
    assert "refresh_token" not in rotated.json()

    replay = await client.post("/auth/session/refresh", headers=_with(first))
    assert replay.status_code == 401
    assert "Max-Age=0" in _cookie(replay)
    # The rotated token died with the family.
    assert (await client.post("/auth/session/refresh", headers=_with(second))).status_code == 401
    async with app.state.session_factory() as session:
        reuse = await session.scalar(
            select(AuditLog).where(
                AuditLog.actor_user_id == user.id,
                AuditLog.action == "auth.refresh_reuse_detected",
            )
        )
        assert reuse is not None
        live = await session.scalar(
            select(RefreshToken).where(
                RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None)
            )
        )
        assert live is None


@integration
async def test_refresh_garbage_cookie_and_disabled_user(
    client: httpx.AsyncClient, make_user: Any, app: FastAPI
) -> None:
    assert (
        await client.post("/auth/session/refresh", headers=_with("not-a-token"))
    ).status_code == 401
    user, _ = await make_user()
    token = _token(_cookie(await _login(client, user.email)))
    async with app.state.session_factory() as session:
        row = await session.get(User, user.id)
        assert row is not None
        row.status = "disabled"
        await session.commit()
    assert (await client.post("/auth/session/refresh", headers=_with(token))).status_code == 403


@integration
async def test_logout_revokes_and_clears_cookie(
    client: httpx.AsyncClient, make_user: Any, app: FastAPI
) -> None:
    user, _ = await make_user()
    token = _token(_cookie(await _login(client, user.email)))
    out = await client.post("/auth/session/logout", headers=_with(token))
    assert out.status_code == 204
    assert "Max-Age=0" in _cookie(out)
    assert (await client.post("/auth/session/refresh", headers=_with(token))).status_code == 401
    async with app.state.session_factory() as session:
        row = await session.scalar(
            select(AuditLog).where(
                AuditLog.actor_user_id == user.id, AuditLog.action == "auth.logout"
            )
        )
        assert row is not None
    # Logging out again (or without a cookie) is still 204.
    assert (await client.post("/auth/session/logout", headers=CSRF)).status_code == 204
