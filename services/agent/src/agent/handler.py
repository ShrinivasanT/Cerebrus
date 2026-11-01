"""Handle one inbound chat message in a single transaction (dedupe, commands, answering)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from agent.approvals import decode
from agent.commands import execute_command, parse_command
from agent.ports import (
    ACTION_FAILED_TEXT,
    ACTION_REJECTED_TEXT,
    ACTION_UNAVAILABLE_TEXT,
    NOT_ACTIVE_TEXT,
    RATE_LIMITED_TEXT,
    TOOLS_NOT_ALLOWED_TEXT,
    TOOLS_UNAVAILABLE_TEXT,
    UNKNOWN_TOOL_TEXT,
    AgentResult,
    Answerer,
    AuditStore,
    BrainClient,
    HistoryTurn,
    IdentityStore,
    LinkedUser,
    MemoryStore,
    PendingAction,
    PendingActionStore,
    ProfileStore,
    ToolAccessStore,
    ToolCall,
    ToolError,
    ToolGateway,
    ToolNotConnectedError,
    ToolPlanner,
    ToolResult,
    ToolSpec,
    UserProfile,
)
from agent.ratelimit import SlidingWindowLimiter
from agent.stores import (
    DedupeStore,
    SqlAuditStore,
    SqlDedupeStore,
    SqlIdentityStore,
    SqlMemoryStore,
    SqlPendingActionStore,
    SqlProfileStore,
    SqlToolAccessStore,
    external_hash,
)
from agent.tool_flow import Reply, ToolContext, connect_reply, propose
from agent.tool_formatting import render_result
from agent.tools import catalog
from agent.tools.intent import RecentToolkits, match_toolkits
from cb_common.chat import Button, InboundChatMessage, OutboundReply
from cb_common.logging import get_logger
from cb_common.spans import NullSpanRecorder, SpanRecorder

log = get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[Any]]
Publish = Callable[[OutboundReply], Awaitable[None]]
RunQuestion = Callable[
    [UUID | None, str, Sequence[HistoryTurn], Sequence[ToolSpec]], Awaitable[AgentResult]
]
# The planner's "connected accounts" sentence for the message being answered. A context variable
# rather than a RunQuestion argument, so injected runners (tests) keep their signature.
_tool_context: ContextVar[str | None] = ContextVar("agent_tool_context", default=None)
# The linked user's own profile for the message being answered, for the same reason.
_profile: ContextVar[UserProfile | None] = ContextVar("agent_profile", default=None)
CONNECTIONS_CACHE_SECONDS = 60.0


@dataclass(frozen=True)
class HandlerConfig:
    history_turns: int = 6
    history_ttl_hours: int = 24
    search_limit: int = 8
    rate_limit_per_minute: int = 20
    link_max_failures: int = 5
    link_failure_window_minutes: int = 15
    toolkits: tuple[str, ...] = ()  # enabled toolkits; empty disables tools
    approval_ttl_minutes: int = 10


@dataclass(frozen=True)
class Stores:
    dedupe: DedupeStore
    identities: IdentityStore
    memory: MemoryStore
    pending: PendingActionStore
    audit: AuditStore
    tool_access: ToolAccessStore | None = None  # None: no tool policies (read and write)
    profiles: ProfileStore | None = None  # None: the model is not told who is asking


StoresFactory = Callable[[Any], Stores]


def sql_stores(session: Any) -> Stores:
    return Stores(
        dedupe=SqlDedupeStore(session),
        identities=SqlIdentityStore(session),
        memory=SqlMemoryStore(session),
        pending=SqlPendingActionStore(session),
        audit=SqlAuditStore(session),
        tool_access=SqlToolAccessStore(session),
        profiles=SqlProfileStore(session),
    )


@dataclass(frozen=True)
class LiveParts:
    """What a config reload swaps: the answering and tool objects and the settings tied to them.
    A message takes one snapshot at its start and finishes on it."""

    answerer: Answerer
    planner: ToolPlanner | None = None
    gateway: ToolGateway | None = None
    toolkits: tuple[str, ...] = ()
    approval_ttl_minutes: int = 10


class _Live:
    """One ``LiveParts`` plus its lazily built question runner (the graph)."""

    def __init__(self, parts: LiveParts, run_question: RunQuestion | None) -> None:
        self.parts = parts
        self.run_question = run_question


class MessageHandler:
    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        brain: BrainClient,
        answerer: Answerer,
        config: HandlerConfig = HandlerConfig(),  # noqa: B008  (frozen dataclass)
        run_question: RunQuestion | None = None,
        stores_factory: StoresFactory = sql_stores,
        limiter: SlidingWindowLimiter | None = None,
        tool_gateway: ToolGateway | None = None,
        planner: ToolPlanner | None = None,
        spans: SpanRecorder | None = None,
    ) -> None:
        self._sessions = session_factory
        self._brain = brain
        self._config = config
        self._injected_runner = run_question
        self._stores_factory = stores_factory
        self._limiter = limiter or SlidingWindowLimiter(config.rate_limit_per_minute)
        self._spans: SpanRecorder = spans or NullSpanRecorder()
        self._connections_cache: dict[UUID, tuple[float, str | None]] = {}
        self._recent_toolkits = RecentToolkits()
        self._live = _Live(
            LiveParts(
                answerer=answerer,
                planner=planner,
                gateway=tool_gateway,
                toolkits=config.toolkits,
                approval_ttl_minutes=config.approval_ttl_minutes,
            ),
            run_question,
        )

    def apply(self, parts: LiveParts) -> None:
        """Atomically swap the answerer, planner, tool gateway and tool settings. Messages
        already running finish on the objects they started with (one reference assignment)."""
        self._live = _Live(parts, self._injected_runner)

    @property
    def parts(self) -> LiveParts:
        return self._live.parts

    def _question_runner(self, live: _Live) -> RunQuestion:
        if live.run_question is None:
            from agent.graph import answer_question, build_graph  # lazy: owned by track A

            graph = build_graph(
                self._brain,
                live.parts.answerer,
                planner=live.parts.planner,
                tool_gateway=live.parts.gateway,
                search_limit=self._config.search_limit,
                spans=self._spans,
            )

            async def run(
                user_id: UUID | None,
                question: str,
                history: Sequence[HistoryTurn],
                tools: Sequence[ToolSpec],
            ) -> AgentResult:
                return await answer_question(
                    graph,
                    user_id=user_id,
                    question=question,
                    history=history,
                    tools=tools,
                    tool_context=_tool_context.get(),
                    profile=_profile.get(),
                )

            live.run_question = run
        return live.run_question

    # --- tool policy -----------------------------------------------------------------------

    @staticmethod
    def _tools_configured(live: _Live) -> bool:
        return live.parts.gateway is not None and bool(live.parts.toolkits)

    async def _tool_context(
        self, stores: Stores, user: LinkedUser | None, live: _Live
    ) -> ToolContext | None:
        """Tools only for a linked, active user, with toolkits enabled and a gateway set. The
        user's tool policies narrow the enabled toolkits: ``none`` removes a toolkit, ``read``
        keeps it read-only; a toolkit without rules stays read and write."""
        parts = live.parts
        if user is None or user.status != "active" or parts.gateway is None:
            return None
        if not parts.toolkits:
            return None
        access = (
            await stores.tool_access.toolkit_access(user.user_id)
            if stores.tool_access is not None
            else {}
        )
        denied = frozenset(t for t in parts.toolkits if access.get(t) == "none")
        return ToolContext(
            user_id=user.user_id,
            gateway=parts.gateway,
            toolkits=tuple(t for t in parts.toolkits if t not in denied),
            pending=stores.pending,
            audit=stores.audit,
            approval_ttl_minutes=parts.approval_ttl_minutes,
            read_only=frozenset(t for t in parts.toolkits if access.get(t) == "read"),
            denied=denied,
            spans=self._spans,
        )

    # --- messages --------------------------------------------------------------------------

    async def handle(self, msg: InboundChatMessage, publish: Publish) -> bool:
        """False = duplicate (nothing published). A publish failure propagates and rolls the
        transaction back, so the queue's retry reprocesses the message."""
        if msg.kind == "callback":
            return await self._handle_callback(msg, publish)
        started = time.perf_counter()
        live = self._live  # this message finishes on these objects even if a reload swaps them
        ext_hash = external_hash(msg.channel, msg.external_user_id)
        async with self._sessions() as session, session.begin():
            stores = self._stores_factory(session)
            if not await stores.dedupe.claim(msg.dedupe_key):
                log.info("agent_duplicate_message", ext_hash=ext_hash)
                return False

            user_id: UUID | None = None
            outcome: str
            reply: Reply
            cited = 0
            tools_used = 0
            allowed = self._limiter.allow(f"{msg.channel}:{msg.external_user_id}")
            user = (
                await stores.identities.resolve(msg.channel, msg.external_user_id)
                if allowed
                else None
            )
            user_id = user.user_id if user else None
            async with self._spans.span("agent.message", user_id=user_id) as root:
                if not allowed:
                    reply, outcome = Reply(RATE_LIMITED_TEXT), "rate_limited"
                else:
                    ctx = await self._tool_context(stores, user, live)
                    cmd = parse_command(msg.text)
                    if cmd is not None:
                        reply = await execute_command(
                            cmd,
                            msg,
                            identities=stores.identities,
                            memory=stores.memory,
                            user=user,
                            link_max_failures=self._config.link_max_failures,
                            link_failure_window_minutes=self._config.link_failure_window_minutes,
                            tools=ctx,
                            tools_configured=self._tools_configured(live),
                        )
                        outcome = f"command:{cmd.name}"
                        if cmd.name in ("reset", "unlink"):
                            self._recent_toolkits.forget(msg.channel, msg.conversation_ref)
                    elif user is not None and user.status != "active":
                        reply, outcome = Reply(NOT_ACTIVE_TEXT), "not_active"
                    else:
                        result = await self._answer(stores, msg, user, ctx, live)
                        reply = await self._answer_reply(msg, result, ctx)
                        outcome = result.outcome
                        cited = len(result.cited_chunk_ids)
                        tools_used = result.tools_used
                root.set(
                    outcome=outcome, cited=cited, linked=user is not None, tools_used=tools_used
                )

            await publish(
                OutboundReply(
                    channel=msg.channel,
                    conversation_ref=msg.conversation_ref,
                    reply_to=msg.message_id,
                    text=reply.text,
                    kind=reply.kind,
                    buttons=reply.buttons,
                )
            )
        log.info(
            "agent_message_handled",
            user_id=str(user_id) if user_id else None,
            ext_hash=ext_hash,
            outcome=outcome,
            cited=cited,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return True

    async def _answer(
        self,
        stores: Stores,
        msg: InboundChatMessage,
        user: LinkedUser | None,
        ctx: ToolContext | None,
        live: _Live,
    ) -> AgentResult:
        cfg = self._config
        user_id = user.user_id if user else None
        since = datetime.now(UTC) - timedelta(hours=cfg.history_ttl_hours)
        history = await stores.memory.load(
            msg.channel,
            msg.conversation_ref,
            user_id,
            limit=cfg.history_turns,
            since=since,
        )
        tools: list[ToolSpec] = []
        routed = self._route_toolkits(msg, ctx)
        if ctx is not None and routed:
            try:
                specs = await ctx.gateway.tools(ctx.user_id, routed)
                # Read-only toolkits: the planner never sees their write tools.
                tools = [
                    t
                    for t in specs
                    if t.toolkit in routed and not (t.write and t.toolkit in ctx.read_only)
                ]
            except ToolError:
                tools = []  # documents still work
        profile = await self._load_profile(stores, user)
        planner_context = " ".join(
            s
            for s in (
                await self._connected_sentence(ctx) if tools else None,
                profile.sentence() if tools and profile is not None else None,
            )
            if s
        )
        token = _tool_context.set(planner_context or None)
        profile_token = _profile.set(profile)
        try:
            result = await self._question_runner(live)(user_id, msg.text, history, tools)
        finally:
            _profile.reset(profile_token)
            _tool_context.reset(token)
        # A tool outcome keeps its toolkits for the follow-up; anything else ends the thread.
        tool_outcome = result.outcome in ("tool_result", "approval_needed", "needs_connection")
        self._recent_toolkits.set(
            msg.channel, msg.conversation_ref, routed if tools and tool_outcome else ()
        )
        # Tool turns are remembered too, so "yes, send it" can refer to the draft just shown.
        if result.outcome in ("answered", "tool_result", "approval_needed"):
            await stores.memory.append(
                msg.channel,
                msg.conversation_ref,
                user_id,
                [
                    HistoryTurn(role="user", text=msg.text),
                    HistoryTurn(
                        role="assistant",
                        text=result.text,
                        cited_chunk_ids=list(result.cited_chunk_ids),
                    ),
                ],
            )
        return result

    @staticmethod
    async def _load_profile(stores: Stores, user: LinkedUser | None) -> UserProfile | None:
        """The linked, active user's own profile; None for anyone else or on a lookup failure
        (the answer then just does not know who is asking)."""
        if user is None or user.status != "active" or stores.profiles is None:
            return None
        try:
            return await stores.profiles.profile(user.user_id)
        except Exception:
            log.warning("profile_lookup_failed")
            return None

    def _route_toolkits(self, msg: InboundChatMessage, ctx: ToolContext | None) -> list[str]:
        """The allowed toolkits this message needs: those it mentions, else (a follow-up) those
        the conversation used last. Empty sends it to documents only, so the tool planner's
        LLM call and its schemas are skipped."""
        if ctx is None or not ctx.toolkits:
            return []
        named = match_toolkits(msg.text, ctx.toolkits)
        if named:
            return named
        recent = self._recent_toolkits.get(msg.channel, msg.conversation_ref)
        return [t for t in ctx.toolkits if t in recent]

    async def _connected_sentence(self, ctx: ToolContext | None) -> str | None:
        """ "Connected accounts: ..." for the planner, cached per user for a minute. Names only;
        a lookup failure just leaves the sentence out."""
        if ctx is None or not ctx.toolkits:
            return None
        now = time.monotonic()
        cached = self._connections_cache.get(ctx.user_id)
        if cached is not None and now - cached[0] < CONNECTIONS_CACHE_SECONDS:
            return cached[1]
        try:
            conns = await ctx.gateway.connections(ctx.user_id, ctx.toolkits)
        except ToolError:
            return None
        label = catalog.TOOLKIT_LABELS
        connected = [label.get(c.toolkit, c.toolkit) for c in conns if c.connected]
        missing = [label.get(c.toolkit, c.toolkit) for c in conns if not c.connected]
        parts = [f"The user has connected: {', '.join(connected)}." if connected else ""]
        if missing:
            parts.append(f"Not connected yet: {', '.join(missing)}.")
        sentence = " ".join(p for p in parts if p) or None
        if len(self._connections_cache) > 10_000:
            self._connections_cache.clear()
        self._connections_cache[ctx.user_id] = (now, sentence)
        return sentence

    async def _answer_reply(
        self, msg: InboundChatMessage, result: AgentResult, ctx: ToolContext | None
    ) -> Reply:
        """Turn the graph's result into a reply; tool outcomes need an allowed user."""
        if result.outcome == "approval_needed":
            call = result.proposal
            toolkit = catalog.toolkit_of(call.slug) if call else None
            if ctx is None:
                return Reply(TOOLS_NOT_ALLOWED_TEXT)
            if call is None or toolkit is None or toolkit not in ctx.toolkits:
                return Reply(UNKNOWN_TOOL_TEXT)
            if not catalog.is_write(call.slug):  # the graph should never propose a read
                return Reply(UNKNOWN_TOOL_TEXT)
            if not ctx.can_write(toolkit):
                return Reply(TOOLS_NOT_ALLOWED_TEXT)
            return await propose(ctx, msg, call, toolkit, result.text)
        if result.outcome == "needs_connection":
            if ctx is None:
                return Reply(TOOLS_NOT_ALLOWED_TEXT)
            if result.toolkit is None or result.toolkit not in ctx.toolkits:
                return Reply(TOOLS_UNAVAILABLE_TEXT)
            return await connect_reply(ctx, result.toolkit)
        return Reply(result.text, "answer")

    # --- approval buttons ------------------------------------------------------------------

    async def _handle_callback(self, msg: InboundChatMessage, publish: Publish) -> bool:
        """Two transactions keep a write at-most-once. Transaction 1 claims the action
        (pending -> executing) and commits before anything runs; the write then runs outside
        any transaction; transaction 2 records the outcome. If anything after transaction 1
        fails, a queue retry hits the dedupe claim, so the write is never repeated."""
        started = time.perf_counter()
        live = self._live
        ext_hash = external_hash(msg.channel, msg.external_user_id)
        action: PendingAction | None = None
        outcome = "callback_unavailable"
        user: LinkedUser | None = None
        decision_label: str | None = None
        # The root span opens once the user is known and stays open through the write, so
        # tool.write nests under it.
        async with AsyncExitStack() as stack:
            root: Any = None
            async with self._sessions() as session, session.begin():
                stores = self._stores_factory(session)
                if not await stores.dedupe.claim(msg.dedupe_key):
                    log.info("agent_duplicate_message", ext_hash=ext_hash)
                    return False
                if not self._limiter.allow(f"{msg.channel}:{msg.external_user_id}"):
                    await publish(self._reply(msg, RATE_LIMITED_TEXT))
                    outcome = "rate_limited"
                else:
                    decoded = decode(msg.callback_data or "")
                    user = await stores.identities.resolve(msg.channel, msg.external_user_id)
                    root = await stack.enter_async_context(
                        self._spans.span("agent.callback", user_id=user.user_id if user else None)
                    )
                    ctx = await self._tool_context(stores, user, live)
                    if decoded is not None and ctx is not None:
                        decision, action_id = decoded
                        decision_label = decision
                        action = await stores.pending.claim(
                            action_id,
                            user_id=ctx.user_id,
                            channel=msg.channel,
                            conversation_ref=msg.conversation_ref,
                            decision=decision,
                        )
                        if action is not None and decision == "reject":
                            await stores.audit.record_tool(
                                ctx.user_id,
                                "tool.reject",
                                toolkit=action.toolkit,
                                slug=action.call.slug,
                                pending_id=action.id,
                            )
                            await publish(self._edit(msg, ACTION_REJECTED_TEXT))
                            outcome, action = "callback_rejected", None
                        elif action is not None and not ctx.can_write(action.toolkit):
                            # Access changed since the preview: nothing runs. The claim is
                            # closed as failed so it cannot be approved again.
                            await stores.pending.finish(action.id, ok=False)
                            action = None
                        elif action is not None:
                            await stores.audit.record_tool(
                                ctx.user_id,
                                "tool.approve",
                                toolkit=action.toolkit,
                                slug=action.call.slug,
                                pending_id=action.id,
                            )
                            outcome = "callback_approved"
                    if outcome == "callback_unavailable":
                        # Identical for malformed, unknown, expired, decided, foreign and
                        # no-longer-permitted actions.
                        await publish(self._edit(msg, ACTION_UNAVAILABLE_TEXT))
            # Transaction 1 is committed here: pending -> executing is durable before the write.
            if action is not None and user is not None:
                outcome = await self._execute_approved(msg, publish, action, user, live)
            if root is not None:
                root.set(decision=decision_label, outcome=outcome)
        log.info(
            "agent_callback_handled",
            user_id=str(user.user_id) if user else None,
            ext_hash=ext_hash,
            outcome=outcome,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return True

    async def _execute_approved(
        self,
        msg: InboundChatMessage,
        publish: Publish,
        action: PendingAction,
        user: LinkedUser,
        live: _Live,
    ) -> str:
        """Run the claimed write once (no retry) and record the outcome in transaction 2."""
        gateway = live.parts.gateway
        assert gateway is not None  # _tool_context guaranteed it
        not_connected: str | None = None
        async with self._spans.span(
            "tool.write", user_id=user.user_id, tool_slug=action.call.slug, toolkit=action.toolkit
        ) as span:
            try:
                result = await gateway.execute(action.user_id, action.call)
            except ToolNotConnectedError as exc:
                not_connected = exc.toolkit
                result = ToolResult(ok=False, error="not connected")
            except Exception as exc:  # the action is claimed: never let it escape un-recorded
                log.warning("agent_tool_execute_failed", error_type=type(exc).__name__)
                result = ToolResult(ok=False, error="unavailable")
            span.set(
                outcome="ok"
                if result.ok
                else ("not_connected" if not_connected is not None else "failed")
            )

        async with self._sessions() as session, session.begin():
            stores = self._stores_factory(session)
            await stores.pending.finish(action.id, ok=result.ok)
            await stores.audit.record_tool(
                action.user_id,
                "tool.execute",
                toolkit=action.toolkit,
                slug=action.call.slug,
                pending_id=action.id,
                ok=result.ok,
            )
            await publish(
                self._edit(msg, "Approved \u2014 done." if result.ok else ACTION_FAILED_TEXT)
            )
            follow_up: Reply
            ctx = await self._tool_context(stores, user, live)
            if not_connected is not None and ctx is not None:
                follow_up = await connect_reply(ctx, not_connected)
            else:
                follow_up = Reply(_result_text(action.call, result), "answer")
            await publish(
                self._reply(msg, follow_up.text, buttons=follow_up.buttons, kind=follow_up.kind)
            )
        return "callback_executed" if result.ok else "callback_failed"

    @staticmethod
    def _edit(msg: InboundChatMessage, text: str) -> OutboundReply:
        """Replace the preview message's text and remove its buttons."""
        return OutboundReply(
            channel=msg.channel,
            conversation_ref=msg.conversation_ref,
            reply_to=msg.message_id,
            text=text,
            kind="system",
            buttons=None,
            edit_message_id=msg.message_id,
        )

    @staticmethod
    def _reply(
        msg: InboundChatMessage,
        text: str,
        *,
        buttons: list[list[Button]] | None = None,
        kind: Literal["answer", "system", "approval"] = "system",
    ) -> OutboundReply:
        return OutboundReply(
            channel=msg.channel,
            conversation_ref=msg.conversation_ref,
            reply_to=msg.message_id,
            text=text,
            kind=kind,
            buttons=buttons,
        )


def _result_text(call: ToolCall, result: ToolResult) -> str:
    try:
        return render_result(call, result)
    except Exception:  # a formatting bug must not hide that the write ran
        return "Done." if result.ok else ACTION_FAILED_TEXT
