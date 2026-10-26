"""Control plane application factory."""

import contextlib
import hashlib
import hmac
import importlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from authlib.integrations.starlette_client import OAuth
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from starlette.middleware.sessions import SessionMiddleware

from cb_common.db import create_engine, create_session_factory
from cb_common.health import build_health_router, db_check, gateway_check, queue_check
from cb_common.logging import TraceIdMiddleware, configure_logging, get_logger
from control_plane import obs
from control_plane.agent_client import build_agent_tools
from control_plane.bootstrap import ensure_bootstrap_admin
from control_plane.jobs import JobPublisher
from control_plane.ratelimit import limiter, rate_limit_handler
from control_plane.routers import (
    admin_portal,
    admin_settings,
    audit,
    auth,
    departments,
    identities,
    internal,
    levels,
    links,
    llm,
    me,
    me_access,
    me_connections,
    me_traces,
    me_usage,
    onboarding,
    policies,
    roles,
    secrets,
    services,
    session,
    signup,
    sources,
    tool_policies,
    traces,
    usage,
    users,
)
from control_plane.security import SecretsCipher
from control_plane.settings import ControlPlaneSettings, load_control_plane_settings

# Importing the Drive connector registers it in cb_connectors.registry so /admin/sources accepts
# type "google_drive". Optional: the package may be absent in a trimmed build, in which case only
# the other registered types (and none, in production) are available.
with contextlib.suppress(ImportError):
    importlib.import_module("cb_connectors.google_drive")

SERVICE = "control-plane"
_SESSION_KEY_LABEL = b"company-brain/oauth-session-cookie/v1"


def _session_secret(jwt_secret: str) -> str:
    """Derive the OAuth state-cookie key from the JWT secret (no extra env var)."""
    return hmac.new(jwt_secret.encode(), _SESSION_KEY_LABEL, hashlib.sha256).hexdigest()


def _build_oauth(settings: ControlPlaneSettings) -> OAuth | None:
    if not settings.google_configured or settings.oidc_client_secret is None:
        return None
    oauth = OAuth()
    oauth.register(
        name="google",
        server_metadata_url=f"{settings.oidc_issuer.rstrip('/')}/.well-known/openid-configuration",
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret.get_secret_value(),
        client_kwargs={"scope": "openid email profile"},
    )
    return oauth


async def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """422 without FastAPI's default ``input``/``ctx`` echo, which would send submitted passwords
    and secret values back in the error body."""
    errors = [
        {"loc": list(err.get("loc", ())), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


def create_app(settings: ControlPlaneSettings | None = None) -> FastAPI:
    cfg = settings or load_control_plane_settings()
    configure_logging(SERVICE, cfg.log_level)
    log = get_logger(__name__)
    # Fails startup on a missing or malformed key.
    cipher = SecretsCipher(cfg.secrets_encryption_key.get_secret_value())

    # Connects to RabbitMQ lazily on first publish, so startup never needs the broker.
    publisher = JobPublisher(cfg.rabbitmq_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(cfg.database_url)
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        try:
            await ensure_bootstrap_admin(
                app.state.session_factory,
                email=cfg.bootstrap_admin_email,
                password=cfg.bootstrap_admin_password.get_secret_value(),
            )
            await obs.start(app, cfg)
            log.info("control_plane_started", app_env=cfg.app_env)
            yield
        finally:
            await obs.stop(app)
            await publisher.close()
            await engine.dispose()

    docs = cfg.app_env == "development"
    app = FastAPI(
        title="Company Brain control plane",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = cfg
    app.state.cipher = cipher
    app.state.publisher = publisher
    app.state.oauth = _build_oauth(cfg)
    app.state.agent_tools = build_agent_tools(cfg)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error_handler)  # type: ignore[arg-type]

    app.add_middleware(
        SessionMiddleware,
        secret_key=_session_secret(cfg.jwt_secret.get_secret_value()),
        same_site="lax",
        https_only=cfg.public_base_url.startswith("https://"),
        max_age=600,
        session_cookie="cb_oauth_state",
    )
    app.add_middleware(TraceIdMiddleware)

    # The engine is created in lifespan, so db_check resolves it lazily.
    async def database_ready() -> None:
        await db_check(app.state.engine)()

    app.include_router(
        build_health_router(
            {
                "db": database_ready,
                "queue": queue_check(cfg.rabbitmq_url),
                "gateway": gateway_check(cfg.litellm_url),
            }
        )
    )
    for module in (
        auth,
        me,
        users,
        roles,
        departments,
        levels,
        identities,
        links,
        secrets,
        policies,
        sources,
        audit,
        llm,
        # Phase 6
        session,
        signup,
        admin_settings,
        internal,
        services,
        tool_policies,
        usage,
        traces,
        # Phase 7
        me_usage,
        me_traces,
        me_access,
        me_connections,
        onboarding,
        admin_portal,
    ):
        app.include_router(module.router)
    return app


def __getattr__(name: str) -> Any:
    """Build ``control_plane.main:app`` on first access so importing the module is cheap
    and tests can call ``create_app(settings)`` without loading the environment."""
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)


_app: FastAPI | None = None
