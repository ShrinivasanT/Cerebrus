"""Frozen interfaces between the agent's parts (graph, answerers, runtime, stores).

Track A implements the graph and answerers against BrainClient/Answerer; track R implements
the runtime and the SQL/HTTP adapters. Tests use in-memory fakes of these protocols.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, TypedDict

from pydantic import BaseModel, ConfigDict, Field

# Replies with fixed wording. NOT_FOUND is identical whether nothing matched or everything that
# matched is forbidden (R5): never vary it by cause.
NOT_FOUND_TEXT = "I couldn't find that in documents you can access."
UNAVAILABLE_TEXT = "Search is temporarily unavailable. Please try again in a minute."
# Command replies. Every /link failure except ALREADY_LINKED uses LINK_INVALID_TEXT.
LINK_OK_PREFIX = "Linked to "  # + email
LINK_INVALID_TEXT = "That code is invalid or has expired. Create a new one and try again."
LINK_ALREADY_TEXT = "This Telegram account is already linked to another user. Send /unlink first."
LINK_COOLDOWN_TEXT = "Too many attempts. Please wait 15 minutes before trying another code."
UNLINKED_TEXT = "Unlinked. You will now get public answers only."
NOT_LINKED_TEXT = "This chat is not linked to an account, so you get public answers only."
NOT_ACTIVE_TEXT = "Your account is not active yet. An admin needs to approve it."
RATE_LIMITED_TEXT = "You're sending messages too quickly. Please wait a moment."
# Tools (Phase 5). ACTION_UNAVAILABLE is identical for expired, already decided, unknown and
# someone else's action: never say which.
TOOLS_NOT_ALLOWED_TEXT = "Actions are only available to linked, active accounts."
TOOLS_UNAVAILABLE_TEXT = "Actions are temporarily unavailable. Please try again in a minute."
UNKNOWN_TOOL_TEXT = "I can't do that action."
BAD_TOOL_ARGS_TEXT = "Usage: /tool SLUG {json arguments}"
ACTION_UNAVAILABLE_TEXT = "This request is no longer available."
ACTION_REJECTED_TEXT = "Cancelled. Nothing was done."
ACTION_FAILED_TEXT = "The action failed."
CONNECT_PREFIX = "Connect your account to use this: "  # + toolkit name; URL goes in a button
# Phase 7: org-level toolkits run as one shared account that only an admin connects.
ORG_MANAGED_TEXT = (
    "{label} uses a shared company account that an admin connects in the dashboard. "
    "Ask an admin to connect it."
)


class RetrievedChunk(BaseModel):
    """Mirror of brain-api's ChunkHit (services/brain/src/brain/access/models.py)."""

    model_config = ConfigDict(frozen=True)

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    external_id: str
    title: str | None
    url: str | None
    source_type: str
    level: str
    text: str
    score: float


class BrainUnavailableError(Exception):
    """brain-api did not answer usefully (network error, 5xx, 503 embedding unavailable)."""


class BrainClient(Protocol):
    async def search(
        self, user_id: uuid.UUID | None, query: str, limit: int
    ) -> list[RetrievedChunk]:
        """POST /v1/search. Raises BrainUnavailableError."""
        ...

    async def verify(
        self, user_id: uuid.UUID | None, chunk_ids: Sequence[uuid.UUID]
    ) -> set[uuid.UUID]:
        """POST /v1/citations/verify: the subset the user may see. Raises BrainUnavailableError.
        An empty ``chunk_ids`` returns set() without a request."""
        ...


class HistoryTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str
    # Chunks an assistant turn cited; re-verified before the turn is reused (empty for user).
    cited_chunk_ids: list[uuid.UUID] = Field(default_factory=list)
    created_at: datetime | None = None


class Draft(BaseModel):
    """Raw answer text. Citations are ``[n]`` markers, n = 1-based index into the chunks the
    answerer was given. Unchecked: the graph's citation step decides what survives."""

    text: str


class Answerer(Protocol):
    async def answer(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        chunks: Sequence[RetrievedChunk],
        user_id: uuid.UUID | None = None,
        profile: str | None = None,
    ) -> Draft:
        """``user_id`` only labels the LLM call (per-user cost); it never reaches the prompt.
        ``profile`` is ``UserProfile.sentence()`` for the system prompt (who is asking)."""
        ...


# --- Tools (Phase 5) -----------------------------------------------------------------------


class ToolSpec(BaseModel):
    """One allowlisted tool as offered to the planner. ``parameters`` is a JSON schema (from
    Composio in live mode, static in fake mode)."""

    model_config = ConfigDict(frozen=True)

    slug: str
    toolkit: str
    write: bool
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class ToolCall(BaseModel):
    slug: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    """``data`` is the tool's own output (user data: never log it). ``error`` is a short,
    secret-free description when ``ok`` is False."""

    ok: bool
    data: Any = None
    error: str | None = None


class ToolkitConnection(BaseModel):
    toolkit: str
    connected: bool


class ToolError(Exception):
    """Base for tool gateway failures. Messages never contain arguments, results or keys."""


class ToolNotConnectedError(ToolError):
    def __init__(self, toolkit: str) -> None:
        super().__init__(f"toolkit not connected: {toolkit}")
        self.toolkit = toolkit


class ToolUnavailableError(ToolError):
    """Composio unreachable, rate limited, 5xx, or misconfigured."""


class ToolGateway(Protocol):
    """Acts as one user (R4: their own Composio user_id = our user UUID). Only catalog slugs are
    ever offered or executed; anything else raises ToolError."""

    async def tools(self, user_id: uuid.UUID, toolkits: Sequence[str]) -> list[ToolSpec]:
        """Catalog tools of these toolkits, in catalog order. Raises ToolUnavailableError."""
        ...

    async def execute(self, user_id: uuid.UUID, call: ToolCall) -> ToolResult:
        """Runs exactly once, no retries. A tool-reported failure is ToolResult(ok=False).
        Raises ToolNotConnectedError, ToolUnavailableError, ToolError (unknown slug)."""
        ...

    async def connect(
        self, user_id: uuid.UUID, toolkit: str, *, callback_url: str | None = None
    ) -> str | None:
        """An https URL where the user authorizes the toolkit, or None when it is connected
        now (fake mode). ``callback_url`` overrides where Composio sends the browser back.
        Raises ToolUnavailableError, ToolError (toolkit not enabled)."""
        ...

    async def connections(
        self, user_id: uuid.UUID, toolkits: Sequence[str]
    ) -> list[ToolkitConnection]: ...

    async def disconnect(self, user_id: uuid.UUID, toolkit: str) -> bool:
        """Revokes and removes the user's connection. False if there was none."""
        ...


# Read-only executor handed to the planner: the graph binds it to the user and refuses writes.
ExecuteRead = Callable[[ToolCall], Awaitable[ToolResult]]


class PlanOutcome(BaseModel):
    """``docs``: answer from documents (the Phase 4 pipeline). ``answer``: ``text`` is the
    final reply after read tools ran. ``propose``: hold ``proposal`` (a write) for approval;
    ``text`` may carry a short lead-in."""

    kind: Literal["docs", "answer", "propose"]
    text: str | None = None
    proposal: ToolCall | None = None
    used_tools: list[str] = Field(default_factory=list)
    rounds: int = 0  # LLM round trips (a span attribute, never content)


class ToolPlanner(Protocol):
    async def plan(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        tools: Sequence[ToolSpec],
        execute_read: ExecuteRead,
        user_id: uuid.UUID | None = None,
        context: str | None = None,
    ) -> PlanOutcome:
        """Never raises: any failure returns PlanOutcome(kind="docs"). ``context`` is a
        sentence for the system prompt naming the accounts the user has connected (Phase 7):
        no message text, only toolkit names."""
        ...


Outcome = Literal[
    "answered", "not_found", "unavailable", "tool_result", "approval_needed", "needs_connection"
]


class AgentResult(BaseModel):
    """What the graph returns. ``text`` is final, Telegram-safe plain text (sources included).

    ``approval_needed``: ``proposal`` is the write to hold; ``text`` is the rendered preview.
    ``needs_connection``: ``toolkit`` must be connected first.
    """

    text: str
    outcome: Outcome
    cited_chunk_ids: list[uuid.UUID] = Field(default_factory=list)
    proposal: ToolCall | None = None
    toolkit: str | None = None
    tools_used: int = 0  # read tools the planner ran (a span attribute)


class AgentState(TypedDict, total=False):
    """LangGraph state."""

    user_id: uuid.UUID | None
    question: str
    history: list[HistoryTurn]
    chunks: list[RetrievedChunk]
    draft: Draft | None
    cited: list[RetrievedChunk]  # verified, in renumbered order
    result: AgentResult
    tools: list[ToolSpec]  # allowed for this user; empty = no planner, docs only
    tool_context: str  # which accounts are connected (planner system prompt); optional
    plan: PlanOutcome
    profile: UserProfile  # the linked, active user's own profile; optional


class LinkedUser(BaseModel):
    user_id: uuid.UUID
    email: str
    status: str  # pending | active | disabled


class UserProfile(BaseModel):
    """Who the model is talking to: only the asking user's own record, never anyone else's."""

    model_config = ConfigDict(frozen=True)

    email: str
    name: str | None = None
    roles: list[str] = Field(default_factory=list)
    departments: list[str] = Field(default_factory=list)

    def sentence(self) -> str:
        """One line for a system prompt."""
        who = f"{self.name} ({self.email})" if self.name else self.email
        roles = ", ".join(self.roles) or "none"
        departments = ", ".join(self.departments) or "none"
        return f"The user is {who}; roles: {roles}; departments: {departments}."


class ProfileStore(Protocol):
    async def profile(self, user_id: uuid.UUID) -> UserProfile | None:
        """The user's name, email, role and department names; None if there is no such user."""
        ...


class RedeemResult(StrEnum):
    OK = "ok"
    INVALID = "invalid"
    ALREADY_LINKED = "already_linked"
    DISABLED = "disabled"


class IdentityStore(Protocol):
    async def resolve(self, channel: str, external_id: str) -> LinkedUser | None: ...

    async def redeem(
        self, channel: str, external_id: str, code_hash: str
    ) -> tuple[RedeemResult, uuid.UUID | None]:
        """control.redeem_link_code(code_hash, channel, external_id)."""
        ...

    async def unlink(self, channel: str, external_id: str) -> bool: ...

    async def failed_link_attempts(
        self, channel: str, external_id: str, since: datetime
    ) -> int: ...

    async def record_failed_link_attempt(self, channel: str, external_id: str) -> None: ...


class MemoryStore(Protocol):
    async def load(
        self,
        channel: str,
        conversation_ref: str,
        user_id: uuid.UUID | None,
        *,
        limit: int,
        since: datetime,
    ) -> list[HistoryTurn]:
        """Oldest first; only turns recorded for exactly this user_id (NULL = anonymous)."""
        ...

    async def append(
        self,
        channel: str,
        conversation_ref: str,
        user_id: uuid.UUID | None,
        turns: Sequence[HistoryTurn],
    ) -> None: ...

    async def clear(self, channel: str, conversation_ref: str) -> None: ...


PendingStatus = Literal["pending", "executing", "executed", "failed", "rejected", "expired"]
Decision = Literal["approve", "reject"]


class PendingAction(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    channel: str
    conversation_ref: str
    toolkit: str
    call: ToolCall
    status: PendingStatus
    expires_at: datetime


class PendingActionStore(Protocol):
    """agent.pending_actions. Runs inside the caller's transaction."""

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        channel: str,
        conversation_ref: str,
        toolkit: str,
        call: ToolCall,
        expires_at: datetime,
    ) -> PendingAction: ...

    async def claim(
        self,
        action_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        channel: str,
        conversation_ref: str,
        decision: Decision,
    ) -> PendingAction | None:
        """Atomic: only a pending, unexpired action of exactly this user and conversation moves
        to ``executing`` (approve) or ``rejected`` (reject). None otherwise. On reject the
        arguments are cleared."""
        ...

    async def finish(self, action_id: uuid.UUID, *, ok: bool) -> None:
        """``executing`` → ``executed`` / ``failed``; clears the arguments."""
        ...


ToolAccess = Literal["none", "read", "write"]


class ToolAccessStore(Protocol):
    async def toolkit_access(self, user_id: uuid.UUID) -> dict[str, ToolAccess]:
        """control.user_toolkit_access(user_id): only toolkits that have rules appear. A toolkit
        absent from the result has no rules, which means read and write."""
        ...


class AuditStore(Protocol):
    async def record_tool(
        self,
        user_id: uuid.UUID,
        action: Literal[
            "tool.propose",
            "tool.approve",
            "tool.reject",
            "tool.execute",
            "tool.connect",
            "tool.disconnect",
        ],
        *,
        toolkit: str,
        slug: str | None = None,
        pending_id: uuid.UUID | None = None,
        ok: bool | None = None,
    ) -> None:
        """control.record_tool_audit(...). Never pass arguments or results."""
        ...


__all__ = [
    "ACTION_FAILED_TEXT",
    "ACTION_REJECTED_TEXT",
    "ACTION_UNAVAILABLE_TEXT",
    "BAD_TOOL_ARGS_TEXT",
    "CONNECT_PREFIX",
    "LINK_ALREADY_TEXT",
    "LINK_COOLDOWN_TEXT",
    "LINK_INVALID_TEXT",
    "LINK_OK_PREFIX",
    "NOT_ACTIVE_TEXT",
    "NOT_FOUND_TEXT",
    "NOT_LINKED_TEXT",
    "ORG_MANAGED_TEXT",
    "RATE_LIMITED_TEXT",
    "TOOLS_NOT_ALLOWED_TEXT",
    "TOOLS_UNAVAILABLE_TEXT",
    "UNAVAILABLE_TEXT",
    "UNKNOWN_TOOL_TEXT",
    "UNLINKED_TEXT",
    "AgentResult",
    "AgentState",
    "Answerer",
    "AuditStore",
    "BrainClient",
    "BrainUnavailableError",
    "Decision",
    "Draft",
    "ExecuteRead",
    "HistoryTurn",
    "IdentityStore",
    "LinkedUser",
    "MemoryStore",
    "Outcome",
    "PendingAction",
    "PendingActionStore",
    "PendingStatus",
    "PlanOutcome",
    "ProfileStore",
    "RedeemResult",
    "RetrievedChunk",
    "ToolAccess",
    "ToolAccessStore",
    "ToolCall",
    "ToolError",
    "ToolGateway",
    "ToolNotConnectedError",
    "ToolPlanner",
    "ToolResult",
    "ToolSpec",
    "ToolUnavailableError",
    "ToolkitConnection",
    "UserProfile",
]
