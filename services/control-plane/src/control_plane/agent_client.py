"""Client for the agent's internal tools API (Phase 7): Composio connections per entity.

The agent owns Composio. An entity is a user id (user-level toolkits) or ``org`` (the shared
account behind org-level toolkits). Authenticated with ``AGENT_INTERNAL_TOKEN``; nginx never
proxies these routes. Failures raise ``AgentUnavailableError`` without the agent's message, and
logs carry only the operation and a status.
"""

import uuid
from collections.abc import Sequence
from typing import Annotated, Literal, Protocol

import httpx
from fastapi import Depends, Request

from cb_common.logging import get_logger
from control_plane.settings import ControlPlaneSettings

log = get_logger(__name__)

TIMEOUT_SECONDS = 45.0  # live Composio calls can take a while
ORG_ENTITY: Literal["org"] = "org"
Entity = uuid.UUID | Literal["org"]


class AgentUnavailableError(Exception):
    """The agent did not answer usefully (not configured, unreachable, 5xx)."""


class ToolkitNotEnabledError(Exception):
    """The agent has this toolkit turned off (composio.toolkits)."""


class AgentTools(Protocol):
    async def connections(self, entity: Entity, toolkits: Sequence[str]) -> dict[str, bool]: ...

    async def connect(
        self, entity: Entity, toolkit: str, callback_url: str | None
    ) -> str | None: ...

    async def disconnect(self, entity: Entity, toolkit: str) -> bool: ...


class HttpAgentTools:
    def __init__(self, base_url: str, token: str | None) -> None:
        self._base = base_url.rstrip("/")
        self._token = token

    def _client(self) -> httpx.AsyncClient:
        if not self._token:
            raise AgentUnavailableError("agent internal token not configured")
        return httpx.AsyncClient(
            base_url=self._base,
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=TIMEOUT_SECONDS,
        )

    async def _send(
        self, op: str, method: str, path: str, *, json: object = None
    ) -> httpx.Response:
        try:
            async with self._client() as client:
                resp = await client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            log.warning("agent_tools_unreachable", op=op, error=type(exc).__name__)
            raise AgentUnavailableError(op) from None
        if resp.status_code == 409:
            raise ToolkitNotEnabledError(op)
        if resp.status_code >= 400:
            log.warning("agent_tools_failed", op=op, status=resp.status_code)
            raise AgentUnavailableError(op)
        return resp

    async def connections(self, entity: Entity, toolkits: Sequence[str]) -> dict[str, bool]:
        if not toolkits:
            return {}
        resp = await self._send("connections", "GET", f"/internal/v1/tools/{entity}/connections")
        rows = resp.json().get("connections", [])
        wanted = set(toolkits)
        return {
            str(r["toolkit"]): bool(r["connected"])
            for r in rows
            if isinstance(r, dict) and r.get("toolkit") in wanted
        }

    async def connect(self, entity: Entity, toolkit: str, callback_url: str | None) -> str | None:
        resp = await self._send(
            "connect",
            "POST",
            f"/internal/v1/tools/{entity}/connect/{toolkit}",
            json={"callback_url": callback_url},
        )
        url = resp.json().get("redirect_url")
        return url if isinstance(url, str) and url.startswith("https://") else None

    async def disconnect(self, entity: Entity, toolkit: str) -> bool:
        resp = await self._send(
            "disconnect", "DELETE", f"/internal/v1/tools/{entity}/connections/{toolkit}"
        )
        return bool(resp.json().get("removed"))


def build_agent_tools(settings: ControlPlaneSettings) -> AgentTools:
    token = (
        settings.agent_internal_token.get_secret_value() if settings.agent_internal_token else None
    )
    return HttpAgentTools(settings.agent_internal_url, token)


def get_agent_tools(request: Request) -> AgentTools:
    tools: AgentTools = request.app.state.agent_tools
    return tools


AgentToolsDep = Annotated[AgentTools, Depends(get_agent_tools)]

__all__ = [
    "ORG_ENTITY",
    "AgentTools",
    "AgentToolsDep",
    "AgentUnavailableError",
    "Entity",
    "HttpAgentTools",
    "ToolkitNotEnabledError",
    "build_agent_tools",
    "get_agent_tools",
]
