"""Routes each toolkit to the right Composio entity (Phase 7).

User-level toolkits (Gmail, Calendar) act as the requesting user. Org-level toolkits (GitHub,
``cb_common.providers``) act as one shared account, the entity ``ORG_USER_ID`` (Composio user id
``org``), which the admin connects in the dashboard. Callers keep passing the requesting user:
tool policies, approvals, audit and spans all stay per user; only the account changes.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from agent.ports import ToolCall, ToolError, ToolGateway, ToolkitConnection, ToolResult, ToolSpec
from agent.tools.catalog import CATALOG, toolkit_of

# The org entity, as the gateways see it (never a real user: control.users ids are random v4).
ORG_USER_ID = uuid.UUID(int=0)
ORG_COMPOSIO_ID = "org"


def composio_user_id(user_id: uuid.UUID) -> str:
    """The Composio user id of an entity."""
    return ORG_COMPOSIO_ID if user_id == ORG_USER_ID else str(user_id)


class OrgRoutingGateway:
    def __init__(self, inner: ToolGateway, org_toolkits: Sequence[str]) -> None:
        self.inner = inner
        self.org_toolkits = frozenset(org_toolkits)

    def is_org(self, toolkit: str) -> bool:
        return toolkit in self.org_toolkits

    def _entity(self, user_id: uuid.UUID, toolkit: str | None) -> uuid.UUID:
        return ORG_USER_ID if toolkit is not None and toolkit in self.org_toolkits else user_id

    async def tools(self, user_id: uuid.UUID, toolkits: Sequence[str]) -> list[ToolSpec]:
        mine = [t for t in toolkits if t not in self.org_toolkits]
        org = [t for t in toolkits if t in self.org_toolkits]
        specs = (await self.inner.tools(user_id, mine)) if mine else []
        if org:
            specs += await self.inner.tools(ORG_USER_ID, org)
        order = {e.slug: n for n, e in enumerate(CATALOG)}
        return sorted(specs, key=lambda s: order.get(s.slug, len(order)))

    async def execute(self, user_id: uuid.UUID, call: ToolCall) -> ToolResult:
        return await self.inner.execute(self._entity(user_id, toolkit_of(call.slug)), call)

    async def connect(
        self, user_id: uuid.UUID, toolkit: str, *, callback_url: str | None = None
    ) -> str | None:
        """Connecting an org toolkit as a user is refused: only the admin connects it, through
        ``connect_entity`` with the org entity."""
        if toolkit in self.org_toolkits:
            raise ToolError("org-level toolkit")
        return await self.inner.connect(user_id, toolkit, callback_url=callback_url)

    async def connections(
        self, user_id: uuid.UUID, toolkits: Sequence[str]
    ) -> list[ToolkitConnection]:
        mine = [t for t in toolkits if t not in self.org_toolkits]
        org = [t for t in toolkits if t in self.org_toolkits]
        found = {
            c.toolkit: c
            for c in [
                *((await self.inner.connections(user_id, mine)) if mine else []),
                *((await self.inner.connections(ORG_USER_ID, org)) if org else []),
            ]
        }
        return [found[t] for t in dict.fromkeys(toolkits) if t in found]

    async def disconnect(self, user_id: uuid.UUID, toolkit: str) -> bool:
        if toolkit in self.org_toolkits:
            raise ToolError("org-level toolkit")
        return await self.inner.disconnect(user_id, toolkit)

    # --- entity-level access for the internal API (the dashboard) ---------------------------

    async def connect_entity(
        self, entity: uuid.UUID, toolkit: str, *, callback_url: str | None = None
    ) -> str | None:
        return await self.inner.connect(entity, toolkit, callback_url=callback_url)

    async def connections_entity(
        self, entity: uuid.UUID, toolkits: Sequence[str]
    ) -> list[ToolkitConnection]:
        return await self.inner.connections(entity, toolkits)

    async def disconnect_entity(self, entity: uuid.UUID, toolkit: str) -> bool:
        return await self.inner.disconnect(entity, toolkit)


__all__ = ["ORG_COMPOSIO_ID", "ORG_USER_ID", "OrgRoutingGateway", "composio_user_id"]
