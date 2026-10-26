"""Dashboard settings for the agent: build the answerer, planner and tool gateway from a config
snapshot and swap them into the handler.

Values resolve as DB value, then the env-derived ``AgentSettings``. A bad combination raises
``ConfigApplyError`` with a short code: tools stay off when Composio is live without a key, and an
LLM backend that cannot be built keeps the previous objects. Nothing here logs setting values.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, cast

from agent.answer import build_answerer
from agent.handler import LiveParts, MessageHandler
from agent.planner import build_planner
from agent.settings import AgentSettings
from agent.tools import catalog
from agent.tools.factory import build_tool_gateway
from agent.tools.sessions import SessionFactory
from cb_common.config_client import ConfigApplyError
from cb_common.config_keys import BY_KEY
from cb_common.logging import get_logger
from cb_common.remote_config import ConfigSnapshot

log = get_logger(__name__)

LLM_KEY_MISSING = "llm_key_missing"
COMPOSIO_KEY_MISSING = "composio_key_missing"
COMPOSIO_UNAVAILABLE = "composio_unavailable"


def _secret(value: Any) -> str | None:
    if value is None:
        return None
    text = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
    return text if text.strip() else None


def _toolkits(snapshot: ConfigSnapshot, cfg: AgentSettings) -> tuple[str, ...]:
    stored = snapshot.get("composio.toolkits")
    if stored is None:
        return cfg.toolkits
    names = tuple(n for n in stored if n in catalog.TOOLKIT_LABELS)
    # An empty COMPOSIO_TOOLKITS in env means "tools off", but the registry reads a blank env as
    # unset and reports its default list. Keep the env's choice unless the list differs.
    if not cfg.toolkits and set(names) == set(BY_KEY["composio.toolkits"].default):
        return ()
    return names


def build_parts(
    cfg: AgentSettings, snapshot: ConfigSnapshot, session_factory: SessionFactory | None
) -> tuple[LiveParts, str | None]:
    """The objects for ``snapshot`` and an error code (None = fully applied).

    On a Composio problem the returned parts have tools off. An LLM problem raises, so the caller
    keeps what it has."""
    backend = cast(
        Literal["fake", "gateway"], snapshot.get("agent.llm_backend") or cfg.agent_llm_backend
    )
    mode = cast(Literal["fake", "live"], snapshot.get("composio.mode") or cfg.composio_mode)
    ttl = int(snapshot.get("tools.approval_ttl_minutes") or cfg.tool_approval_ttl_minutes)
    llm_key = _secret(cfg.litellm_agent_key)
    try:
        answerer = build_answerer(
            backend, litellm_url=cfg.litellm_url, api_key=llm_key, model=cfg.agent_chat_model
        )
    except ValueError:
        raise ConfigApplyError(LLM_KEY_MISSING) from None

    toolkits = _toolkits(snapshot, cfg)
    if not toolkits:
        return LiveParts(answerer=answerer, approval_ttl_minutes=ttl), None
    api_key = _secret(snapshot.get("composio.api_key")) or _secret(cfg.composio_api_key)
    if mode == "live" and api_key is None:
        return LiveParts(answerer=answerer, approval_ttl_minutes=ttl), COMPOSIO_KEY_MISSING
    callback = snapshot.get("composio.callback_url") or cfg.composio_callback_url
    try:
        gateway = build_tool_gateway(
            mode,
            api_key=api_key,
            toolkits=toolkits,
            session_factory=session_factory,
            fake_log=cfg.fake_composio_log,
            callback_url=callback,
        )
        planner = build_planner(
            backend, litellm_url=cfg.litellm_url, api_key=llm_key, model=cfg.agent_chat_model
        )
    except Exception:  # composio SDK import/construct problems: tools off, documents still work
        return LiveParts(answerer=answerer, approval_ttl_minutes=ttl), COMPOSIO_UNAVAILABLE
    return (
        LiveParts(
            answerer=answerer,
            planner=planner,
            gateway=gateway,
            toolkits=toolkits,
            approval_ttl_minutes=ttl,
        ),
        None,
    )


def make_subscriber(
    handler: MessageHandler, cfg: AgentSettings, session_factory: SessionFactory | None
) -> Callable[[ConfigSnapshot], Any]:
    """The ``RemoteConfig.subscribe`` callback: swap in the new objects, then raise the error
    code (if any) so the revision is reported as failed."""

    async def on_change(snapshot: ConfigSnapshot) -> None:
        parts, error = build_parts(cfg, snapshot, session_factory)
        handler.apply(parts)
        log.info(
            "agent_config_applied",
            revision=snapshot.revision,
            tools="on" if parts.gateway is not None else "off",
            error_code=error,
        )
        if error is not None:
            raise ConfigApplyError(error)

    return on_change


__all__ = ["COMPOSIO_KEY_MISSING", "LLM_KEY_MISSING", "build_parts", "make_subscriber"]
