"""Fixtures for the config/observability end-to-end suite (integration; skips without TEST_*).

An in-process control-plane app (real database as ``control_plane``, per-service config tokens
generated for the test) is driven through ``httpx.ASGITransport``. Control-plane and S1 modules
are imported inside fixtures so collection works before they exist and without the TEST_*
variables. Every row a test creates is removed again (as superuser where the roles cannot).
"""

from __future__ import annotations

import os
import secrets
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from dotenv import dotenv_values
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from cb_common import config_keys

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = (
    "TEST_DATABASE_URL",
    "TEST_SUPERUSER_DATABASE_URL",
    "TEST_AGENT_DATABASE_URL",
)
# Settings the suite writes; removed again in teardown whatever the test did.
TOUCHED_KEYS = (
    "tools.approval_ttl_minutes",
    "composio.mode",
    "composio.api_key",
    "llm.openai_api_key",
    "llm.default_chat_model",
)


def require_urls(*names: str) -> dict[str, str]:
    values = {n: os.environ.get(n, "") for n in names}
    missing = [n for n, v in values.items() if not v]
    if missing:
        pytest.skip(f"{', '.join(missing)} not set")
    return values


@pytest.fixture
def urls() -> dict[str, str]:
    return require_urls(*REQUIRED)


@pytest.fixture
def tokens() -> dict[str, str]:
    """One fresh token per polling service."""
    return {svc: f"e2e-{svc}-{secrets.token_hex(16)}" for svc in config_keys.SERVICES}


@pytest.fixture
def cp_settings(urls: dict[str, str], tokens: dict[str, str]):  # type: ignore[no-untyped-def]
    from control_plane.settings import ControlPlaneSettings

    path = ROOT / ".env"
    if not path.exists():
        pytest.skip(".env not found")
    env = {k: v for k, v in dotenv_values(path).items() if v is not None}
    extra = {"config_token_" + svc.replace("-", "_"): tok for svc, tok in tokens.items()}
    return ControlPlaneSettings(
        app_env="test",
        database_url=urls["TEST_DATABASE_URL"],
        rabbitmq_url=os.environ.get("TEST_RABBITMQ_URL", "amqp://u:p@127.0.0.1:1/"),
        secrets_encryption_key=env["SECRETS_ENCRYPTION_KEY"],  # type: ignore[arg-type]
        jwt_secret=env["JWT_SECRET"],  # type: ignore[arg-type]
        bootstrap_admin_email=env["BOOTSTRAP_ADMIN_EMAIL"],
        bootstrap_admin_password=env["BOOTSTRAP_ADMIN_PASSWORD"],  # type: ignore[arg-type]
        google_workspace_domain="corp.test",
        **extra,  # type: ignore[arg-type]
    )


@pytest.fixture
async def super_engine(urls: dict[str, str]) -> AsyncIterator[AsyncEngine]:
    from cb_common.db import create_engine

    engine = create_engine(urls["TEST_SUPERUSER_DATABASE_URL"])
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def app(cp_settings, super_engine: AsyncEngine):  # type: ignore[no-untyped-def]
    from control_plane.main import create_app
    from control_plane.ratelimit import reset_rate_limits

    reset_rate_limits()
    application = create_app(cp_settings)
    async with application.router.lifespan_context(application):
        try:
            yield application
        finally:
            async with super_engine.begin() as conn:
                for key in TOUCHED_KEYS:
                    await conn.execute(
                        text("DELETE FROM control.settings WHERE key = :k"), {"k": key}
                    )
                    await conn.execute(
                        text("DELETE FROM control.secrets WHERE name = :n"),
                        {"n": config_keys.secret_name(key)},
                    )
                await conn.execute(
                    text("DELETE FROM control.service_status WHERE service = 'agent'")
                )


@pytest.fixture
async def client(app) -> AsyncIterator[httpx.AsyncClient]:  # type: ignore[no-untyped-def]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


@pytest.fixture
async def admin_headers(client: httpx.AsyncClient, cp_settings) -> dict[str, str]:  # type: ignore[no-untyped-def]
    resp = await client.post(
        "/auth/login",
        json={
            "email": cp_settings.bootstrap_admin_email,
            "password": cp_settings.bootstrap_admin_password.get_secret_value(),
        },
    )
    assert resp.status_code == 200, "bootstrap admin login failed"
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def agent_factory(urls: dict[str, str]) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions as agent_service (INSERT-only on obs.trace_spans)."""
    from cb_common.db import create_engine, create_session_factory

    engine = create_engine(urls["TEST_AGENT_DATABASE_URL"])
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def trace_id() -> str:
    return f"e2e-{uuid.uuid4().hex}"


@pytest.fixture
async def span_cleanup(super_engine: AsyncEngine, trace_id: str) -> AsyncIterator[str]:
    """Yields the test's trace id; deletes its spans afterwards (agent_service cannot)."""
    try:
        yield trace_id
    finally:
        async with super_engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM obs.trace_spans WHERE trace_id = :t"), {"t": trace_id}
            )
