"""Channel gateway application factory: health endpoints and the runner lifespan."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from cb_common.config_client import build_remote_config
from cb_common.health import Check, build_health_router, queue_check
from cb_common.logging import TraceIdMiddleware, configure_logging, get_logger
from cb_common.queue import QueueClient
from cb_common.remote_config import RemoteConfig
from channel_gateway.manager import GatewayManager, RunnerLike
from channel_gateway.settings import GatewaySettings, load_gateway_settings

SERVICE = "channel-gateway"


def create_app(
    settings: GatewaySettings | None = None,
    *,
    runner: RunnerLike | None = None,
    checks: Mapping[str, Check] | None = None,
    remote_config: RemoteConfig | None = None,
) -> FastAPI:
    """``runner``, ``checks`` and ``remote_config`` are injectable for tests. By default the
    ``telegram.*`` settings come from the control plane (``build_remote_config``, env as the
    fallback) and a ``GatewayManager`` builds and rebuilds the runner from them; readiness
    checks the queue only."""
    cfg = settings or load_gateway_settings()
    configure_logging(SERVICE, cfg.log_level)
    log = get_logger(__name__)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        queue: QueueClient | None = None
        active: RunnerLike | GatewayManager
        if runner is not None:
            active = runner
        else:
            queue = QueueClient(cfg.rabbitmq_url)
            await queue.connect()
            active = GatewayManager(cfg, queue, remote_config or build_remote_config(SERVICE))
            app.state.manager = active
        await active.start()
        mode = active.mode if isinstance(active, GatewayManager) else cfg.telegram_mode
        log.info("channel_gateway_started", app_env=cfg.app_env, mode=mode)
        try:
            yield
        finally:
            await active.stop()
            if queue is not None:
                await queue.close()

    docs = cfg.app_env == "development"
    app = FastAPI(
        title="Company Brain channel gateway",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = cfg
    app.add_middleware(TraceIdMiddleware)
    app.include_router(
        build_health_router(
            checks if checks is not None else {"queue": queue_check(cfg.rabbitmq_url)}
        )
    )

    @app.get("/internal/v1/bot", include_in_schema=False)
    async def bot() -> dict[str, dict[str, str | None]]:
        """The bot's public username (Telegram getMe), for the dashboard's "Open in Telegram"
        link. Only on the internal network; it is public information anyway."""
        manager = getattr(app.state, "manager", None)
        username = manager.bot_username if isinstance(manager, GatewayManager) else None
        return {"telegram": {"username": username}}

    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Build ``channel_gateway.main:app`` on first access (cheap import, testable factory)."""
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
