"""In-memory fakes for unit tests (and the e2e suite): brain, stores, session, queue."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

from agent import handler as _handler
from agent.handler import Stores
from agent.ports import (
    AgentResult,
    BrainUnavailableError,
    Decision,
    HistoryTurn,
    LinkedUser,
    Outcome,
    PendingAction,
    PendingStatus,
    RedeemResult,
    RetrievedChunk,
    ToolAccess,
    ToolCall,
    ToolError,
    ToolkitConnection,
    ToolNotConnectedError,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
    UserProfile,
)
from agent.tools import catalog
from cb_common.chat import InboundChatMessage, OutboundReply


class FakeBrain:
    """Canned search hits; ``allowed`` is what ``verify`` lets through."""

    def __init__(
        self,
        hits: Sequence[RetrievedChunk] = (),
        allowed: set[uuid.UUID] | None = None,
        *,
        unavailable: bool = False,
    ) -> None:
        self.hits = list(hits)
        self.allowed: set[uuid.UUID] = (
            {h.chunk_id for h in self.hits} if allowed is None else set(allowed)
        )
        self.unavailable = unavailable
        self.calls: list[tuple[str, uuid.UUID | None, Any]] = []

    async def search(
        self, user_id: uuid.UUID | None, query: str, limit: int
    ) -> list[RetrievedChunk]:
        self.calls.append(("search", user_id, query))
        if self.unavailable:
            raise BrainUnavailableError("fake")
        return self.hits[:limit]

    async def verify(
        self, user_id: uuid.UUID | None, chunk_ids: Sequence[uuid.UUID]
    ) -> set[uuid.UUID]:
        if not chunk_ids:
            return set()
        self.calls.append(("verify", user_id, list(chunk_ids)))
        if self.unavailable:
            raise BrainUnavailableError("fake")
        return {c for c in chunk_ids if c in self.allowed}


class FakeIdentityStore:
    """Linked accounts keyed by (channel, external_id); codes keyed by code_hash."""

    def __init__(self) -> None:
        self.links: dict[tuple[str, str], LinkedUser] = {}
        self.codes: dict[str, LinkedUser] = {}
        self.failures: list[tuple[str, str, datetime]] = []
        self.redeem_calls = 0

    def add_link(self, channel: str, external_id: str, user: LinkedUser) -> None:
        self.links[(channel, external_id)] = user

    def add_code(self, code_hash: str, user: LinkedUser) -> None:
        self.codes[code_hash] = user

    async def resolve(self, channel: str, external_id: str) -> LinkedUser | None:
        return self.links.get((channel, external_id))

    async def redeem(
        self, channel: str, external_id: str, code_hash: str
    ) -> tuple[RedeemResult, uuid.UUID | None]:
        self.redeem_calls += 1
        user = self.codes.get(code_hash)
        if user is None:
            return RedeemResult.INVALID, None
        existing = self.links.get((channel, external_id))
        if existing is not None and existing.user_id != user.user_id:
            return RedeemResult.ALREADY_LINKED, None
        if user.status == "disabled":
            return RedeemResult.DISABLED, None
        del self.codes[code_hash]
        self.links[(channel, external_id)] = user
        return RedeemResult.OK, user.user_id

    async def unlink(self, channel: str, external_id: str) -> bool:
        return self.links.pop((channel, external_id), None) is not None

    async def failed_link_attempts(self, channel: str, external_id: str, since: datetime) -> int:
        return sum(
            1 for c, e, at in self.failures if c == channel and e == external_id and at >= since
        )

    async def record_failed_link_attempt(self, channel: str, external_id: str) -> None:
        self.failures.append((channel, external_id, datetime.now(tz=UTC)))


class FakeProfileStore:
    """Profiles keyed by user id; ``fail`` makes every lookup raise."""

    def __init__(self) -> None:
        self.profiles: dict[uuid.UUID, UserProfile] = {}
        self.fail = False

    async def profile(self, user_id: uuid.UUID) -> UserProfile | None:
        if self.fail:
            raise RuntimeError("permission denied")
        return self.profiles.get(user_id)


class FakeMemoryStore:
    def __init__(self) -> None:
        self.turns: list[tuple[str, str, uuid.UUID | None, HistoryTurn]] = []
        self.cleared: list[tuple[str, str]] = []

    async def load(
        self,
        channel: str,
        conversation_ref: str,
        user_id: uuid.UUID | None,
        *,
        limit: int,
        since: datetime,
    ) -> list[HistoryTurn]:
        rows = [
            t
            for c, r, u, t in self.turns
            if c == channel and r == conversation_ref and u == user_id
        ]
        return rows[-limit:] if limit > 0 else []

    async def append(
        self,
        channel: str,
        conversation_ref: str,
        user_id: uuid.UUID | None,
        turns: Sequence[HistoryTurn],
    ) -> None:
        for t in turns:
            self.turns.append((channel, conversation_ref, user_id, t))

    async def clear(self, channel: str, conversation_ref: str) -> None:
        self.cleared.append((channel, conversation_ref))
        self.turns = [
            row for row in self.turns if not (row[0] == channel and row[1] == conversation_ref)
        ]


class FakeDedupeStore:
    def __init__(self) -> None:
        self.seen: set[str] = set()

    async def claim(self, dedupe_key: str) -> bool:
        if dedupe_key in self.seen:
            return False
        self.seen.add(dedupe_key)
        return True


class FakePendingActionStore:
    """Same claim rules as the SQL store: only a pending, unexpired action of exactly this user
    and conversation can be claimed, and only once."""

    def __init__(self) -> None:
        self.actions: dict[uuid.UUID, PendingAction] = {}

    async def create(
        self,
        *,
        user_id: uuid.UUID,
        channel: str,
        conversation_ref: str,
        toolkit: str,
        call: ToolCall,
        expires_at: datetime,
    ) -> PendingAction:
        action = PendingAction(
            id=uuid.uuid4(),
            user_id=user_id,
            channel=channel,
            conversation_ref=conversation_ref,
            toolkit=toolkit,
            call=call,
            status="pending",
            expires_at=expires_at,
        )
        self.actions[action.id] = action
        return action

    async def claim(
        self,
        action_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        channel: str,
        conversation_ref: str,
        decision: Decision,
    ) -> PendingAction | None:
        action = self.actions.get(action_id)
        if (
            action is None
            or action.user_id != user_id
            or action.channel != channel
            or action.conversation_ref != conversation_ref
            or action.status != "pending"
            or action.expires_at <= datetime.now(UTC)
        ):
            return None
        status: PendingStatus = "executing" if decision == "approve" else "rejected"
        call = action.call if decision == "approve" else ToolCall(slug=action.call.slug)
        claimed = action.model_copy(update={"status": status, "call": call})
        self.actions[action_id] = claimed
        return claimed

    async def finish(self, action_id: uuid.UUID, *, ok: bool) -> None:
        action = self.actions[action_id]
        if action.status == "executing":
            self.actions[action_id] = action.model_copy(
                update={
                    "status": "executed" if ok else "failed",
                    "call": ToolCall(slug=action.call.slug),
                }
            )


class FakeAuditStore:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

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
        self.records.append(
            {
                "user_id": user_id,
                "action": action,
                "toolkit": toolkit,
                "slug": slug,
                "pending_id": pending_id,
                "ok": ok,
            }
        )

    def actions(self) -> list[str]:
        return [r["action"] for r in self.records]


class FakeToolAccessStore:
    """Per-user toolkit access, as control.user_toolkit_access returns it (rules only)."""

    def __init__(self) -> None:
        self.rules: dict[uuid.UUID, dict[str, ToolAccess]] = {}
        self.calls = 0

    def set(self, user_id: uuid.UUID, rules: dict[str, ToolAccess]) -> None:
        self.rules[user_id] = dict(rules)

    async def toolkit_access(self, user_id: uuid.UUID) -> dict[str, ToolAccess]:
        self.calls += 1
        return dict(self.rules.get(user_id, {}))


class StubToolGateway:
    """A scriptable ToolGateway for handler tests (K's FakeToolGateway is the richer fake).

    Users start connected to nothing unless listed in ``connected``; ``connect`` returns
    ``connect_url`` (None connects at once)."""

    def __init__(self, toolkits: Sequence[str] = catalog.ALL_TOOLKITS) -> None:
        self.toolkits = list(toolkits)
        self.connected: set[tuple[uuid.UUID, str]] = set()
        self.connect_url: str | None = "https://connect.example.test/auth"
        self.unavailable = False
        self.fail_next_execute: Exception | None = None
        self.executed: list[tuple[uuid.UUID, ToolCall]] = []
        self.connect_calls: list[tuple[uuid.UUID, str]] = []

    async def tools(self, user_id: uuid.UUID, toolkits: Sequence[str]) -> list[ToolSpec]:
        if self.unavailable:
            raise ToolUnavailableError("fake")
        return [
            ToolSpec(slug=e.slug, toolkit=e.toolkit, write=e.write, description=e.slug)
            for e in catalog.CATALOG
            if e.toolkit in toolkits
        ]

    async def execute(self, user_id: uuid.UUID, call: ToolCall) -> ToolResult:
        toolkit = catalog.toolkit_of(call.slug)
        if toolkit is None or toolkit not in self.toolkits:
            raise ToolError("unknown tool")
        if self.unavailable:
            raise ToolUnavailableError("fake")
        if (user_id, toolkit) not in self.connected:
            raise ToolNotConnectedError(toolkit)
        if self.fail_next_execute is not None:
            exc, self.fail_next_execute = self.fail_next_execute, None
            raise exc
        self.executed.append((user_id, call))
        return ToolResult(ok=True, data={"id": "fake-1", "items": []})

    async def connect(self, user_id: uuid.UUID, toolkit: str) -> str | None:
        if self.unavailable:
            raise ToolUnavailableError("fake")
        if toolkit not in self.toolkits:
            raise ToolError("toolkit not enabled")
        self.connect_calls.append((user_id, toolkit))
        if self.connect_url is None:
            self.connected.add((user_id, toolkit))
        return self.connect_url

    async def connections(
        self, user_id: uuid.UUID, toolkits: Sequence[str]
    ) -> list[ToolkitConnection]:
        return [
            ToolkitConnection(toolkit=t, connected=(user_id, t) in self.connected) for t in toolkits
        ]

    async def disconnect(self, user_id: uuid.UUID, toolkit: str) -> bool:
        had = (user_id, toolkit) in self.connected
        self.connected.discard((user_id, toolkit))
        return had


class FakeSession:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        try:
            yield
        except BaseException:
            self.rolled_back = True
            raise
        else:
            self.committed = True


class FakeSessionFactory:
    def __init__(self) -> None:
        self.sessions: list[FakeSession] = []

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[FakeSession]:
        session = FakeSession()
        self.sessions.append(session)
        yield session


class FakeStores:
    """One set of fakes; ``factory`` is a ``stores_factory`` for MessageHandler."""

    def __init__(self) -> None:
        self.dedupe = FakeDedupeStore()
        self.identities = FakeIdentityStore()
        self.memory = FakeMemoryStore()
        self.pending = FakePendingActionStore()
        self.audit = FakeAuditStore()
        self.tool_access = FakeToolAccessStore()
        self.profiles = FakeProfileStore()

    def factory(self, _session: Any) -> Stores:
        return Stores(
            dedupe=self.dedupe,
            identities=self.identities,
            memory=self.memory,
            pending=self.pending,
            audit=self.audit,
            tool_access=self.tool_access,
            profiles=self.profiles,
        )


USER = LinkedUser(user_id=uuid.uuid4(), email="alice@demo.test", status="active")


def make_msg(
    text: str,
    *,
    ext: str = "1001",
    key: str | None = None,
    message_id: str = "m1",
    chat: str = "1001",
    kind: Literal["message", "callback"] = "message",
    callback_data: str | None = None,
) -> InboundChatMessage:
    return InboundChatMessage(
        channel="telegram",
        external_user_id=ext,
        conversation_ref=chat,
        message_id=message_id,
        text=text,
        received_at=datetime.now(UTC),
        dedupe_key=key or f"telegram:{uuid.uuid4()}",
        kind=kind,
        callback_data=callback_data,
    )


class Recorder:
    def __init__(self) -> None:
        self.replies: list[OutboundReply] = []

    async def publish(self, reply: OutboundReply) -> None:
        self.replies.append(reply)


class FakeRunner:
    """Stands in for the graph; records (user_id, question, history) and, in ``tools_seen``,
    the tools offered. ``result`` overrides the canned answer."""

    def __init__(self, outcome: Outcome = "answered") -> None:
        self.outcome: Outcome = outcome
        self.cited = [uuid.uuid4()]
        self.result: AgentResult | None = None
        self.calls: list[tuple[uuid.UUID | None, str, list[HistoryTurn]]] = []
        self.tools_seen: list[list[ToolSpec]] = []
        self.profiles_seen: list[UserProfile | None] = []
        self.contexts_seen: list[str | None] = []

    async def __call__(
        self,
        user_id: uuid.UUID | None,
        question: str,
        history: object,
        tools: Sequence[ToolSpec] = (),
    ) -> AgentResult:
        self.calls.append((user_id, question, list(history)))  # type: ignore[call-overload]
        self.tools_seen.append(list(tools))
        self.profiles_seen.append(_handler._profile.get())
        self.contexts_seen.append(_handler._tool_context.get())
        if self.result is not None:
            return self.result
        return AgentResult(
            text=f"answer to {question}",
            outcome=self.outcome,
            cited_chunk_ids=self.cited if self.outcome == "answered" else [],
        )
