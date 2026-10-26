"""Shared tool flows for the message path, the /tool command and the callback path.

A ``Reply`` is what a flow hands back; the handler turns it into an ``OutboundReply``. Nothing
here logs message text, arguments or results.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from agent.approvals import approval_buttons
from agent.ports import (
    ORG_MANAGED_TEXT,
    TOOLS_UNAVAILABLE_TEXT,
    AuditStore,
    PendingActionStore,
    ToolCall,
    ToolError,
    ToolGateway,
)
from agent.tool_formatting import render_connect
from agent.tools.catalog import TOOLKIT_LABELS
from agent.tools.routing import OrgRoutingGateway
from cb_common.chat import Button, InboundChatMessage
from cb_common.spans import NullSpanRecorder, SpanRecorder


@dataclass(frozen=True)
class Reply:
    text: str
    kind: Literal["answer", "system", "approval"] = "system"
    buttons: list[list[Button]] | None = None


@dataclass(frozen=True)
class ToolContext:
    """Everything a tool flow needs for one allowed user (linked, active, tools configured)."""

    user_id: UUID
    gateway: ToolGateway
    toolkits: tuple[str, ...]
    pending: PendingActionStore
    audit: AuditStore
    approval_ttl_minutes: int = 10
    # Tool policies (control.user_toolkit_access): ``toolkits`` already excludes the denied ones.
    read_only: frozenset[str] = frozenset()  # enabled toolkits where this user may not write
    denied: frozenset[str] = frozenset()  # enabled toolkits removed for this user
    spans: SpanRecorder = field(default_factory=NullSpanRecorder)

    def can_write(self, toolkit: str) -> bool:
        return toolkit in self.toolkits and toolkit not in self.read_only

    def is_org(self, toolkit: str) -> bool:
        """Org-level toolkits use the shared account: users never connect or remove it."""
        return isinstance(self.gateway, OrgRoutingGateway) and self.gateway.is_org(toolkit)


async def propose(
    ctx: ToolContext, msg: InboundChatMessage, call: ToolCall, toolkit: str, preview: str
) -> Reply:
    """Hold a write for approval (same transaction as the caller) and offer the buttons."""
    expires_at = datetime.now(UTC) + timedelta(minutes=ctx.approval_ttl_minutes)
    action = await ctx.pending.create(
        user_id=ctx.user_id,
        channel=msg.channel,
        conversation_ref=msg.conversation_ref,
        toolkit=toolkit,
        call=call,
        expires_at=expires_at,
    )
    await ctx.audit.record_tool(
        ctx.user_id, "tool.propose", toolkit=toolkit, slug=call.slug, pending_id=action.id
    )
    return Reply(preview, "approval", approval_buttons(action.id))


async def connect_reply(ctx: ToolContext, toolkit: str) -> Reply:
    """A URL button to authorize ``toolkit``, or "Connected" when it connected at once."""
    label = TOOLKIT_LABELS.get(toolkit, toolkit)
    if ctx.is_org(toolkit):
        return Reply(ORG_MANAGED_TEXT.format(label=label))
    try:
        url = await ctx.gateway.connect(ctx.user_id, toolkit)
        if url is None:
            return Reply(f"Connected {label}. Ask again.")
        return Reply(
            render_connect(toolkit), "system", [[Button(text=f"Connect {label}", url=url)]]
        )
    except (ToolError, ValueError):  # ValueError: a button url that is not https
        return Reply(TOOLS_UNAVAILABLE_TEXT)


__all__ = ["Reply", "ToolContext", "connect_reply", "propose"]
