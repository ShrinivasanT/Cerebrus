"""Internal tools API for the dashboard (Phase 7), on the agent's :8004, never proxied by nginx.

The control plane calls it with ``AGENT_INTERNAL_TOKEN`` to list, start and remove Composio
connections. ``{entity}`` is a user id (user-level toolkits only) or ``org`` (org-level
toolkits only, the shared account the admin connects). It wraps the gateway's ``connect``,
``connections`` and ``disconnect``; nothing here runs a tool. Logs carry the operation only.
"""

from __future__ import annotations

import hmac
import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel

from agent.handler import LiveParts
from agent.ports import ToolError, ToolUnavailableError
from agent.tools.routing import ORG_COMPOSIO_ID, ORG_USER_ID, OrgRoutingGateway
from cb_common.logging import get_logger

log = get_logger(__name__)


class ConnectIn(BaseModel):
    callback_url: str | None = None


class ConnectOut(BaseModel):
    redirect_url: str | None


class ConnectionRow(BaseModel):
    toolkit: str
    connected: bool


class ConnectionsOut(BaseModel):
    connections: list[ConnectionRow]


class DisconnectOut(BaseModel):
    removed: bool


def build_internal_router(token: str | None, parts: Callable[[], LiveParts]) -> APIRouter:
    """``parts`` returns the handler's current objects (a config reload swaps them)."""

    async def auth(authorization: Annotated[str | None, Header()] = None) -> None:
        if not token:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no token configured")
        scheme, _, presented = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            presented.strip().encode(), token.encode()
        ):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token")

    router = APIRouter(prefix="/internal/v1/tools", dependencies=[Depends(auth)])

    def resolve(entity: str) -> tuple[uuid.UUID, OrgRoutingGateway | None, tuple[str, ...]]:
        """The entity id, the gateway (None = tools off) and the toolkits it may use."""
        if entity == ORG_COMPOSIO_ID:
            entity_id = ORG_USER_ID
        else:
            try:
                entity_id = uuid.UUID(entity)
            except ValueError:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown entity") from None
            if entity_id == ORG_USER_ID:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown entity")
        current = parts()
        gateway = current.gateway
        if not isinstance(gateway, OrgRoutingGateway):
            return entity_id, None, ()
        org = entity_id == ORG_USER_ID
        toolkits = tuple(t for t in current.toolkits if gateway.is_org(t) == org)
        return entity_id, gateway, toolkits

    def check(toolkit: str, gateway: OrgRoutingGateway | None, toolkits: tuple[str, ...]) -> None:
        if gateway is None or toolkit not in toolkits:
            raise HTTPException(status.HTTP_409_CONFLICT, "toolkit not enabled for this entity")

    @router.get("/{entity}/connections", response_model=ConnectionsOut)
    async def connections(entity: str) -> ConnectionsOut:
        entity_id, gateway, toolkits = resolve(entity)
        if gateway is None or not toolkits:
            return ConnectionsOut(connections=[])
        try:
            rows = await gateway.connections_entity(entity_id, toolkits)
        except ToolError:
            log.warning("internal_connections_failed")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from None
        return ConnectionsOut(
            connections=[ConnectionRow(toolkit=r.toolkit, connected=r.connected) for r in rows]
        )

    @router.post("/{entity}/connect/{toolkit}", response_model=ConnectOut)
    async def connect(entity: str, toolkit: str, body: ConnectIn | None = None) -> ConnectOut:
        entity_id, gateway, toolkits = resolve(entity)
        check(toolkit, gateway, toolkits)
        assert gateway is not None
        try:
            url = await gateway.connect_entity(
                entity_id, toolkit, callback_url=body.callback_url if body else None
            )
        except ToolUnavailableError:
            log.warning("internal_connect_failed")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from None
        except ToolError:
            raise HTTPException(status.HTTP_409_CONFLICT, "toolkit not enabled") from None
        log.info("internal_connect", org=entity_id == ORG_USER_ID, redirect=url is not None)
        return ConnectOut(redirect_url=url)

    @router.delete("/{entity}/connections/{toolkit}", response_model=DisconnectOut)
    async def disconnect(entity: str, toolkit: str) -> DisconnectOut:
        entity_id, gateway, toolkits = resolve(entity)
        check(toolkit, gateway, toolkits)
        assert gateway is not None
        try:
            removed = await gateway.disconnect_entity(entity_id, toolkit)
        except ToolError:
            log.warning("internal_disconnect_failed")
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable") from None
        log.info("internal_disconnect", org=entity_id == ORG_USER_ID, removed=removed)
        return DisconnectOut(removed=removed)

    return router


__all__ = ["build_internal_router"]
