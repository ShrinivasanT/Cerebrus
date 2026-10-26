"""POST /auth/signup: switch, domain allowlist, no enumeration, pending password user."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from cb_common.models import AuditLog, User
from control_plane import config_service
from control_plane.deps import get_session
from control_plane.main import create_app
from control_plane.security import verify_password
from control_plane.settings import ControlPlaneSettings

TEST_DOMAIN = "corp.test"
PASSWORD = "a long enough password"


def _patch_settings(monkeypatch: pytest.MonkeyPatch, **values: Any) -> None:
    base: dict[str, Any] = {
        "signup.password_enabled": True,
        "signup.allowed_domains": [],
        "oidc.workspace_domain": TEST_DOMAIN,
    }
    base.update(values)

    async def effective_value(*args: Any) -> Any:
        return base.get(args[-1])

    monkeypatch.setattr(config_service, "effective_value", effective_value)


def _body(email: str) -> dict[str, Any]:
    return {"email": email, "password": PASSWORD, "name": "New Person"}


# --- unit (no database reached) ---------------------------------------------------------------


@pytest.fixture
async def unit_client(unit_settings: ControlPlaneSettings) -> AsyncIterator[httpx.AsyncClient]:
    application: FastAPI = create_app(unit_settings)

    async def no_session() -> AsyncIterator[None]:
        yield None

    application.dependency_overrides[get_session] = no_session
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_signup_disabled_is_403(
    unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_settings(monkeypatch, **{"signup.password_enabled": False})
    resp = await unit_client.post("/auth/signup", json=_body(f"a@{TEST_DOMAIN}"))
    assert resp.status_code == 403
    assert resp.json() == {"detail": "signup is disabled"}


@pytest.mark.parametrize(
    ("allowed", "email"),
    [
        ([], "a@evil.test"),  # empty list means the workspace domain
        (["other.test"], f"a@{TEST_DOMAIN}"),
        ([TEST_DOMAIN], "no-at-sign"),
        ([TEST_DOMAIN], f"@{TEST_DOMAIN}"),
    ],
)
async def test_signup_domain_not_allowed_is_422(
    unit_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    allowed: list[str],
    email: str,
) -> None:
    _patch_settings(monkeypatch, **{"signup.allowed_domains": allowed})
    resp = await unit_client.post("/auth/signup", json=_body(email))
    assert resp.status_code == 422
    assert resp.json() == {"detail": "email domain not allowed"}


async def test_signup_validates_body_without_echoing_password(
    unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_settings(monkeypatch)
    resp = await unit_client.post(
        "/auth/signup", json={"email": f"a@{TEST_DOMAIN}", "password": "tiny-pw"}
    )
    assert resp.status_code == 422
    assert "tiny-pw" not in resp.text


async def test_signup_rate_limited_per_ip(
    unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_settings(monkeypatch, **{"signup.password_enabled": False})
    codes = [
        (await unit_client.post("/auth/signup", json=_body(f"a@{TEST_DOMAIN}"))).status_code
        for _ in range(6)
    ]
    assert codes == [403] * 5 + [429]


# --- integration -----------------------------------------------------------------------------


@pytest.mark.integration
async def test_signup_creates_pending_password_user(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_settings(monkeypatch, **{"signup.allowed_domains": ["Example.Test"]})
    email = f"sign-{uuid.uuid4().hex[:10]}@example.test"
    try:
        resp = await client.post("/auth/signup", json=_body(email.upper()))
        assert resp.status_code == 202
        assert resp.json() == {"status": "received"}
        async with app.state.session_factory() as session:
            user = await session.scalar(select(User).where(User.email == email))
            assert user is not None
            assert (user.status, user.auth_provider, user.name) == (
                "pending",
                "password",
                "New Person",
            )
            assert user.password_hash and PASSWORD not in user.password_hash
            assert verify_password(user.password_hash, PASSWORD)
            audit = (
                await session.scalars(select(AuditLog).where(AuditLog.actor_user_id == user.id))
            ).all()
            assert [a.action for a in audit] == ["auth.signup"]
            assert PASSWORD not in str(audit[0].meta)
        # The new user can log in (pending users reach /me only).
        login = await client.post("/auth/login", json={"email": email, "password": PASSWORD})
        assert login.status_code == 200
    finally:
        async with app.state.session_factory() as session:
            await session.execute(delete(User).where(User.email == email))
            await session.commit()


@pytest.mark.integration
async def test_signup_existing_email_changes_nothing(
    app: FastAPI, client: httpx.AsyncClient, make_user: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_settings(monkeypatch, **{"signup.allowed_domains": ["test.example"]})
    existing, _ = await make_user(status="active", roles=["member"])
    resp = await client.post("/auth/signup", json=_body(existing.email))
    assert resp.status_code == 202
    assert resp.json() == {"status": "received"}
    async with app.state.session_factory() as session:
        user = await session.get(User, existing.id)
        assert user is not None
        assert user.status == "active"
        assert verify_password(user.password_hash or "", "correct horse battery staple")
        n = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.actor_user_id == existing.id, AuditLog.action == "auth.signup")
        )
        assert n == 0
