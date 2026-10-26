"""Agent service: runs the chat worker and serves health on :8004."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from agent.brain_client import HttpBrainClient
from agent.handler import HandlerConfig, MessageHandler
from agent.reload import make_subscriber
from agent.settings import AgentSettings, load_agent_settings
from agent.worker import AgentWorker
from cb_common.db import create_engine, create_session_factory
from cb_common.health import Check, build_health_router, db_check, queue_check
from cb_common.logging import TraceIdMiddleware, configure_logging, get_logger
from cb_common.queue import QueueClient
from cb_common.remote_config import RemoteConfig
from cb_common.spans import NullSpanRecorder, SpanRecorder

SERVICE = "agent"


def _span_recorder(sessions: Any) -> SpanRecorder:
    try:
        from cb_common.span_recorder import SqlSpanRecorder

        return SqlSpanRecorder(sessions, SERVICE)
    except Exception:  # spans are optional: never block startup
        return NullSpanRecorder()


def _remote_config() -> RemoteConfig:
    from cb_common.config_client import build_remote_config

    return build_remote_config(SERVICE)


def create_app(
    settings: AgentSettings | None = None, remote_config: RemoteConfig | None = None
) -> FastAPI:
    cfg = settings or load_agent_settings()
    configure_logging(SERVICE, cfg.log_level)
    log = get_logger(__name__)

    # Imported here so importing the module (and its tests) does not need track A's graph code.
    from agent.answer import build_answerer
    from agent.planner import build_planner
    from agent.tools.factory import build_tool_gateway

    engine = create_engine(cfg.database_url)
    sessions = create_session_factory(engine)
    brain = HttpBrainClient(cfg.brain_api_url, cfg.brain_api_token.get_secret_value())
    answerer = build_answerer(
        cfg.agent_llm_backend,
        litellm_url=cfg.litellm_url,
        api_key=cfg.litellm_agent_key.get_secret_value() if cfg.litellm_agent_key else None,
        model=cfg.agent_chat_model,
    )
    toolkits = cfg.toolkits
    gateway = (
        build_tool_gateway(
            cfg.composio_mode,
            api_key=cfg.composio_api_key.get_secret_value() if cfg.composio_api_key else None,
            toolkits=toolkits,
            session_factory=sessions,
            fake_log=cfg.fake_composio_log,
            callback_url=cfg.composio_callback_url,
        )
        if toolkits
        else None
    )
    planner = (
        build_planner(
            cfg.agent_llm_backend,
            litellm_url=cfg.litellm_url,
            api_key=cfg.litellm_agent_key.get_secret_value() if cfg.litellm_agent_key else None,
            model=cfg.agent_chat_model,
        )
        if toolkits
        else None
    )
    handler = MessageHandler(
        session_factory=sessions,
        brain=brain,
        answerer=answerer,
        config=HandlerConfig(
            history_turns=cfg.agent_history_turns,
            history_ttl_hours=cfg.agent_history_ttl_hours,
            search_limit=cfg.agent_search_limit,
            rate_limit_per_minute=cfg.agent_rate_limit_per_minute,
            toolkits=toolkits,
            approval_ttl_minutes=cfg.tool_approval_ttl_minutes,
        ),
        tool_gateway=gateway,
        planner=planner,
        spans=_span_recorder(sessions),
    )
    # Dashboard settings: each new revision rebuilds the answerer, planner and tool gateway and
    # swaps them into the handler. The env-derived settings above are the fallback.
    rc = remote_config or _remote_config()
    rc.subscribe(make_subscriber(handler, cfg, sessions))
    queue = QueueClient(cfg.rabbitmq_url)
    worker = AgentWorker(
        queue=queue,
        handler=handler,
        session_factory=sessions,
        history_ttl_hours=cfg.agent_history_ttl_hours,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await rc.start()  # the first fetch runs the subscriber, so the handler is in sync
        await queue.connect()
        await worker.start()
        log.info(
            "agent_started",
            app_env=cfg.app_env,
            backend=cfg.agent_llm_backend,
            composio_mode=cfg.composio_mode if toolkits else "off",
        )
        try:
            yield
        finally:
            await worker.stop()
            await rc.stop()
            await queue.close()
            await brain.aclose()
            await engine.dispose()

    app = FastAPI(title="Company Brain Agent", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = cfg
    app.add_middleware(TraceIdMiddleware)
    checks: dict[str, Check] = {"db": db_check(engine), "queue": queue_check(cfg.rabbitmq_url)}
    app.include_router(build_health_router(checks))
    from agent.internal_api import build_internal_router

    token = cfg.agent_internal_token.get_secret_value() if cfg.agent_internal_token else None
    app.include_router(build_internal_router(token, lambda: handler.parts))
    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Build ``agent.main:app`` on first access so importing the module is cheap."""
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
