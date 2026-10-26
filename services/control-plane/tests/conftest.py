"""Shared fixtures for control-plane tests.

Unit tests use ``unit_settings`` (dummy values, no services needed).
Integration tests use ``settings`` / ``app`` / ``client`` / ``admin_headers`` / ``make_user``;
they need ``TEST_DATABASE_URL`` (see ``scripts/test_env.sh``) and the repo's ``.env``.
"""

import base64
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from dotenv import dotenv_values
from fastapi import Depends, FastAPI
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cb_common.db import create_engine, create_session_factory
from cb_common.jobs import JobType
from cb_common.models import Role, User, UserRole
from cb_connectors import registry
from cb_connectors.fake import FakeConnector
from control_plane.deps import require_active, require_admin
from control_plane.jobs import get_publisher
from control_plane.main import create_app
from control_plane.ratelimit import reset_rate_limits
from control_plane.security import create_access_token, hash_password
from control_plane.settings import ControlPlaneSettings

ROOT = Path(__file__).resolve().parents[3]
TEST_DOMAIN = "corp.test"
DEFAULT_PASSWORD = "correct horse battery staple"

MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]


@pytest.fixture(autouse=True)
def _reset_rate_limits() -> None:
    reset_rate_limits()


@pytest.fixture
def unit_settings() -> ControlPlaneSettings:
    return ControlPlaneSettings(
        app_env="test",
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none",
        rabbitmq_url="amqp://u:p@127.0.0.1:1/",
        secrets_encryption_key=base64.b64encode(os.urandom(32)).decode(),  # type: ignore[arg-type]
        jwt_secret="unit-test-jwt-secret",  # type: ignore[arg-type]
        bootstrap_admin_email="admin@example.com",
        bootstrap_admin_password="unit-test-password",  # type: ignore[arg-type]
        google_workspace_domain=TEST_DOMAIN,
    )


def _env_file_values() -> dict[str, str]:
    path = ROOT / ".env"
    if not path.exists():
        pytest.skip(".env not found")
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


@pytest.fixture
def settings() -> ControlPlaneSettings:
    """Real secrets from .env, database from TEST_DATABASE_URL, Google 'configured' with dummies."""
    db_url = os.environ.get("TEST_DATABASE_URL")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL not set")
    env = _env_file_values()
    return ControlPlaneSettings(
        app_env="test",
        database_url=db_url,
        rabbitmq_url=os.environ.get("TEST_RABBITMQ_URL", "amqp://u:p@127.0.0.1:1/"),
        secrets_encryption_key=env["SECRETS_ENCRYPTION_KEY"],  # type: ignore[arg-type]
        jwt_secret=env["JWT_SECRET"],  # type: ignore[arg-type]
        bootstrap_admin_email=env["BOOTSTRAP_ADMIN_EMAIL"],
        bootstrap_admin_password=env["BOOTSTRAP_ADMIN_PASSWORD"],  # type: ignore[arg-type]
        oidc_client_id="test-client-id",
        oidc_client_secret="test-client-secret",  # type: ignore[arg-type]
        google_workspace_domain=TEST_DOMAIN,
    )


@pytest.fixture
async def app(settings: ControlPlaneSettings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)

    # Probe routes that exist only in tests, so dependency behaviour is testable before the
    # real admin routers have routes.
    async def member_probe() -> dict[str, bool]:
        return {"ok": True}

    application.add_api_route("/_test/member", member_probe, dependencies=[Depends(require_active)])
    application.add_api_route("/_test/admin", member_probe, dependencies=[Depends(require_admin)])

    async with application.router.lifespan_context(application):
        yield application


class RecordingPublisher:
    """Stands in for ``JobPublisher``: records jobs instead of talking to RabbitMQ."""

    def __init__(self) -> None:
        self.jobs: list[tuple[JobType, uuid.UUID]] = []
        self.fail = False

    async def publish_source_job(self, job_type: JobType, source_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("broker down")
        self.jobs.append((job_type, source_id))

    async def publish_user_drive_job(self, job_type: JobType, user_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("broker down")
        self.jobs.append((job_type, user_id))


@pytest.fixture
def publisher(app: FastAPI) -> RecordingPublisher:
    fake = RecordingPublisher()
    app.dependency_overrides[get_publisher] = lambda: fake
    return fake


@pytest.fixture
async def brain_session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions as the brain_worker role, for seeding and cleaning ``brain`` rows that the
    control_plane role may only read (sync state) or not delete (sources)."""
    url = os.environ.get("TEST_BRAIN_DATABASE_URL")
    if not url:
        pytest.skip("TEST_BRAIN_DATABASE_URL not set")
    engine = create_engine(url)
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def _register_fake_connector() -> None:
    """The ``fake`` source type lets API tests create sources without a real connector."""
    if "fake" not in registry.available():
        registry.register(FakeConnector)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def admin_headers(
    client: httpx.AsyncClient, settings: ControlPlaneSettings
) -> dict[str, str]:
    """Authorization header for the bootstrap admin, obtained through a real login."""
    resp = await client.post(
        "/auth/login",
        json={
            "email": settings.bootstrap_admin_email,
            "password": settings.bootstrap_admin_password.get_secret_value(),
        },
    )
    assert resp.status_code == 200, "bootstrap admin login failed"
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def make_user(app: FastAPI, settings: ControlPlaneSettings) -> AsyncIterator[MakeUser]:
    """Create users directly in the DB. Returns ``(user, auth_headers)``; cleans up afterwards.

    ``make_user(status="active", roles=["admin"], password=..., email=...)``. Headers carry a
    directly minted access token (no login, so rate limits are untouched). Audit rows stay
    (append-only); their actor FK is ON DELETE SET NULL.
    """
    created: list[uuid.UUID] = []

    async def factory(
        *,
        status: str = "active",
        roles: list[str] | None = None,
        password: str | None = DEFAULT_PASSWORD,
        email: str | None = None,
        auth_provider: str = "password",
    ) -> tuple[User, dict[str, str]]:
        async with app.state.session_factory() as session:
            user = User(
                email=email or f"u-{uuid.uuid4().hex[:12]}@test.example",
                name="Test User",
                password_hash=hash_password(password) if password else None,
                status=status,
                auth_provider=auth_provider,
            )
            session.add(user)
            await session.flush()
            for name in roles or []:
                role_id = await session.scalar(select(Role.id).where(Role.name == name))
                assert role_id is not None, f"unknown role {name}"
                session.add(UserRole(user_id=user.id, role_id=role_id))
            await session.commit()
        created.append(user.id)
        token = create_access_token(
            user.id,
            settings.jwt_secret.get_secret_value(),
            timedelta(minutes=settings.access_token_ttl_minutes),
        )
        return user, {"Authorization": f"Bearer {token}"}

    yield factory

    for user_id in created:
        try:
            async with app.state.session_factory() as session:
                await session.execute(delete(User).where(User.id == user_id))
                await session.commit()
        except DBAPIError:
            pass  # rows created by a test may still reference the user (e.g. secrets.created_by)


def unique_email() -> str:
    return f"u-{uuid.uuid4().hex[:12]}@test.example"


__all__ = ["DEFAULT_PASSWORD", "TEST_DOMAIN", "MakeUser", "RecordingPublisher", "unique_email"]
