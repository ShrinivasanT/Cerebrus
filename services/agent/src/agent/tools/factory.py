"""Chooses the tool gateway from settings."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from agent.ports import ToolGateway
from agent.tools.fake import FakeToolGateway
from agent.tools.live import LiveToolGateway
from agent.tools.routing import OrgRoutingGateway
from agent.tools.sessions import SessionFactory
from cb_common.providers import org_toolkits


def build_tool_gateway(
    mode: Literal["fake", "live"],
    *,
    api_key: str | None,
    toolkits: Sequence[str],
    session_factory: SessionFactory | None,
    fake_log: Path | None,
    callback_url: str | None,
) -> ToolGateway:
    """Org-level toolkits (``cb_common.providers``) act as the shared org account."""
    inner: ToolGateway
    if mode == "fake":
        inner = FakeToolGateway(toolkits, log_path=fake_log)
    else:
        if not api_key:
            raise ValueError("COMPOSIO_API_KEY is required when COMPOSIO_MODE=live")
        if session_factory is None:
            raise ValueError("live tools need a database session factory")
        inner = LiveToolGateway(api_key, toolkits, session_factory, callback_url=callback_url)
    return OrgRoutingGateway(inner, sorted(org_toolkits()))


__all__ = ["build_tool_gateway"]
