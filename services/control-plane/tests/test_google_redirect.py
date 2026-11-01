"""Google sign-in: redirect URI, cookie + 302 on success, ``?error=`` codes on failure, and the
OIDC client cache. Unit tests need no services; integration tests use a real database."""

import contextlib
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select
from starlette.responses import RedirectResponse

from cb_common.models import Identity, User
from control_plane import config_service, oidc
from control_plane.deps import get_session
from control_plane.main import create_app
from control_plane.settings import ControlPlaneSettings

TEST_DOMAIN = "corp.test"
DASHBOARD = "http://localhost:3000"


class FakeGoogle:
    def __init__(self, claims: dict[str, Any] | None = None, fail: bool = False) -> None:
        self.claims = claims or {}
        self.fail = fail
        self.redirect: dict[str, Any] = {}

    async def authorize_access_token(self, request: Any) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("mismatching_state")
        return {"userinfo": self.claims}

    async def authorize_redirect(self, request: Any, redirect_uri: str, **kw: Any) -> Any:
        self.redirect = {"redirect_uri": redirect_uri, **kw}
        return RedirectResponse("https://accounts.example/auth")


def _claims(**override: Any) -> dict[str, Any]:
    base = {
        "sub": f"sub-{uuid.uuid4().hex}",
        "email": f"g-{uuid.uuid4().hex[:10]}@{TEST_DOMAIN}",
        "email_verified": True,
        "hd": TEST_DOMAIN,
        "name": "G",
    }
    return {**base, **override}


def _patch_oidc(
    monkeypatch: pytest.MonkeyPatch, fake: FakeGoogle | None, domain: str = TEST_DOMAIN
) -> None:
    values: dict[str, Any] = {
        "oidc.client_id": "cid" if fake else None,
        "oidc.client_secret": "csecret" if fake else None,
        "oidc.workspace_domain": domain,
    }

    async def effective_value(*args: Any) -> Any:
        return values.get(args[-1])

    monkeypatch.setattr(config_service, "effective_value", effective_value)
    monkeypatch.setattr(oidc, "get_google_client", lambda settings, config: fake)


@pytest.fixture
def unit_app(unit_settings: ControlPlaneSettings) -> FastAPI:
    application = create_app(unit_settings)

    async def no_session() -> AsyncIterator[None]:
        yield None

    application.dependency_overrides[get_session] = no_session
    # Stand-in factory: effective_value is monkeypatched, so the session is never used.
    application.state.session_factory = lambda: contextlib.nullcontext(object())
    return application


@pytest.fixture
async def unit_client(unit_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=unit_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# --- unit ------------------------------------------------------------------------------------


async def test_start_uses_dashboard_redirect_uri_and_workspace_domain(
    unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGoogle()
    _patch_oidc(monkeypatch, fake)
    resp = await unit_client.get("/auth/google/start")
    assert resp.status_code in (302, 307)
    assert fake.redirect["redirect_uri"] == f"{DASHBOARD}/api/auth/google/callback"
    assert fake.redirect["hd"] == TEST_DOMAIN


async def test_start_and_callback_503_when_not_configured(
    unit_app: FastAPI, unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_oidc(monkeypatch, None)
    unit_app.state.settings.oidc_client_id = None
    unit_app.state.settings.oidc_client_secret = None
    assert (await unit_client.get("/auth/google/start")).status_code == 503
    assert (await unit_client.get("/auth/google/callback")).status_code == 503


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"hd": "evil.test"}, "domain"),
        ({"hd": None}, "domain"),
        ({"email_verified": False}, "unverified"),
        ({"email_verified": None}, "unverified"),
        ({"sub": None}, "failed"),
    ],
)
async def test_callback_error_codes(
    unit_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    override: dict[str, Any],
    code: str,
) -> None:
    _patch_oidc(monkeypatch, FakeGoogle(_claims(**override)))
    resp = await unit_client.get("/auth/google/callback")
    assert resp.status_code == 302
    assert resp.headers["location"] == f"{DASHBOARD}/login?error={code}"
    assert "set-cookie" not in resp.headers


async def test_personal_domain_start_sends_no_hd(
    unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGoogle()
    _patch_oidc(monkeypatch, fake, domain="gmail.com")
    resp = await unit_client.get("/auth/google/start")
    assert resp.status_code in (302, 307)
    assert "hd" not in fake.redirect


@pytest.mark.parametrize(
    "override",
    [
        {"hd": "corp.test", "email": "a@corp.test"},  # a Workspace account
        {"hd": None, "email": "a@corp.test"},  # a personal account on a non-Gmail address
        {"hd": "gmail.com", "email": "a@gmail.com"},  # never a real claim: refuse anyway
    ],
)
async def test_personal_domain_refuses_other_accounts(
    unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, override: dict[str, Any]
) -> None:
    _patch_oidc(monkeypatch, FakeGoogle(_claims(**override)), domain="gmail.com")
    resp = await unit_client.get("/auth/google/callback")
    assert resp.headers["location"] == f"{DASHBOARD}/login?error=domain"


@pytest.mark.parametrize(
    ("claims", "domain", "allowed"),
    [
        ({"hd": "corp.test"}, "corp.test", True),
        ({}, "corp.test", False),
        ({}, "gmail.com", True),
        ({"hd": None}, "googlemail.com", True),
        ({"hd": "corp.test"}, "gmail.com", False),
    ],
)
def test_domain_allowed(claims: dict[str, Any], domain: str, allowed: bool) -> None:
    from control_plane.routers.auth import _domain_allowed

    email = "a@corp.test" if claims.get("hd") else "a@gmail.com"
    assert _domain_allowed(claims, email, domain) is allowed


async def test_callback_authlib_failure_redirects_failed(
    unit_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_oidc(monkeypatch, FakeGoogle(fail=True))
    resp = await unit_client.get("/auth/google/callback")
    assert resp.status_code == 302
    assert resp.headers["location"] == f"{DASHBOARD}/login?error=failed"


async def test_oidc_client_is_cached_and_rebuilt_on_change(
    unit_settings: ControlPlaneSettings,
) -> None:
    oidc.reset_cache()
    a = oidc.OidcConfig("id1", "s1", TEST_DOMAIN)
    first = oidc.get_google_client(unit_settings, a)
    assert oidc.get_google_client(unit_settings, a) is first
    assert (
        oidc.get_google_client(unit_settings, oidc.OidcConfig("id1", "s2", TEST_DOMAIN))
        is not first
    )
    oidc.reset_cache()


def test_oidc_config_repr_hides_secret() -> None:
    assert "topsecret" not in repr(oidc.OidcConfig("id", "topsecret", TEST_DOMAIN))


# --- integration -----------------------------------------------------------------------------


@pytest.fixture
def cleanup_user(app: FastAPI) -> Callable[[str], Any]:
    async def run(email: str) -> None:
        async with app.state.session_factory() as session:
            await session.execute(delete(User).where(User.email == email))
            await session.commit()

    return run


@pytest.mark.integration
async def test_callback_success_sets_cookie_and_redirects_pending(
    app: FastAPI,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_user: Callable[[str], Any],
) -> None:
    claims = _claims()
    _patch_oidc(monkeypatch, FakeGoogle(claims))
    try:
        first = await client.get("/auth/google/callback")
        assert first.status_code == 302
        assert first.headers["location"] == f"{DASHBOARD}/pending"
        cookie = first.headers["set-cookie"]
        assert cookie.startswith("cb_refresh=")
        assert "HttpOnly" in cookie
        assert "samesite=strict" in cookie.lower()
        assert "Path=/api/auth/session" in cookie

        again = await client.get("/auth/google/callback")
        assert again.headers["location"] == f"{DASHBOARD}/pending"
        async with app.state.session_factory() as session:
            n = await session.scalar(
                select(func.count())
                .select_from(Identity)
                .where(Identity.external_id == claims["sub"])
            )
            assert n == 1
            user = await session.scalar(select(User).where(User.email == claims["email"]))
            assert user is not None
            user.status = "active"
            await session.commit()
        done = await client.get("/auth/google/callback")
        assert done.headers["location"] == f"{DASHBOARD}/"
    finally:
        await cleanup_user(claims["email"])


@pytest.mark.integration
async def test_callback_conflict_and_disabled(
    app: FastAPI,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    make_user: Any,
    cleanup_user: Callable[[str], Any],
) -> None:
    existing, _ = await make_user(email=f"ex-{uuid.uuid4().hex[:8]}@{TEST_DOMAIN}")
    _patch_oidc(monkeypatch, FakeGoogle(_claims(email=existing.email)))
    resp = await client.get("/auth/google/callback")
    assert resp.headers["location"] == f"{DASHBOARD}/login?error=conflict"
    assert "set-cookie" not in resp.headers

    claims = _claims()
    _patch_oidc(monkeypatch, FakeGoogle(claims))
    try:
        await client.get("/auth/google/callback")
        async with app.state.session_factory() as session:
            user = await session.scalar(select(User).where(User.email == claims["email"]))
            assert user is not None
            user.status = "disabled"
            await session.commit()
        resp = await client.get("/auth/google/callback")
        assert resp.headers["location"] == f"{DASHBOARD}/login?error=disabled"
        assert "set-cookie" not in resp.headers
    finally:
        await cleanup_user(claims["email"])
