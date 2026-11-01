"""The agent's LangGraph: filter_history -> [plan | profile] -> retrieve -> answer ->
check_citations -> format.

``profile`` answers questions about the user themself ("what is my role?") from their own
profile and ends the turn; it runs only for a linked, active user and never with tools.

The optional ``plan`` node (Phase 5) runs only when the user has tools and a planner and gateway
are wired. It either hands over to the unchanged documents path or finishes the turn itself
(tool_result / approval_needed / needs_connection). Without tools the graph is exactly Phase 4.

Every reply passes through ``check_citations``; only chunks retrieved this turn and verified by
brain-api can be cited. The not-found reply is one fixed text whatever the cause (R5).
LangSmith tracing is never enabled here.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from langgraph.graph import END, START, StateGraph

from agent.citations import apply_citations, extract_markers
from agent.formatting import format_reply
from agent.ports import (
    NOT_FOUND_TEXT,
    TOOLS_UNAVAILABLE_TEXT,
    UNAVAILABLE_TEXT,
    UNKNOWN_TOOL_TEXT,
    AgentResult,
    AgentState,
    Answerer,
    BrainClient,
    BrainUnavailableError,
    HistoryTurn,
    PlanOutcome,
    ToolCall,
    ToolError,
    ToolGateway,
    ToolNotConnectedError,
    ToolPlanner,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
    UserProfile,
)
from agent.profile import is_about_self, render_profile
from agent.tool_formatting import clean_text, render_connect, render_proposal
from agent.tools.catalog import is_write
from cb_common.logging import get_logger
from cb_common.spans import NullSpanRecorder, SpanRecorder

logger = get_logger(__name__)

_NOT_FOUND = AgentResult(text=NOT_FOUND_TEXT, outcome="not_found")
_UNAVAILABLE = AgentResult(text=UNAVAILABLE_TEXT, outcome="unavailable")
_UNKNOWN_TOOL = AgentResult(text=UNKNOWN_TOOL_TEXT, outcome="tool_result")


def _drop_unverified(history: Sequence[HistoryTurn], verified: set[UUID]) -> list[HistoryTurn]:
    kept: list[HistoryTurn] = []
    for turn in history:
        if turn.role == "assistant" and any(c not in verified for c in turn.cited_chunk_ids):
            if kept and kept[-1].role == "user":
                kept.pop()
            continue
        kept.append(turn)
    return kept


def build_graph(
    brain: BrainClient,
    answerer: Answerer,
    *,
    planner: ToolPlanner | None = None,
    tool_gateway: ToolGateway | None = None,
    search_limit: int = 8,
    spans: SpanRecorder | None = None,
) -> Any:
    rec: SpanRecorder = spans or NullSpanRecorder()

    async def filter_history(state: AgentState) -> dict[str, Any]:
        history = list(state.get("history", []))
        ids = list(
            dict.fromkeys(c for t in history if t.role == "assistant" for c in t.cited_chunk_ids)
        )
        if not ids:
            return {"history": history}
        try:
            async with rec.span("brain.verify", user_id=state.get("user_id"), side="client") as s:
                try:
                    verified = await brain.verify(state.get("user_id"), ids)
                except BrainUnavailableError:
                    s.fail("brain_unavailable")
                    raise
                s.set(result_count=len(verified))
        except BrainUnavailableError:
            logger.warning("history_verify_unavailable")
            return {"history": []}
        return {"history": _drop_unverified(history, verified)}

    async def plan(state: AgentState) -> dict[str, Any]:
        assert planner is not None and tool_gateway is not None
        user_id = state.get("user_id")
        specs = {t.slug: t for t in state.get("tools", [])}
        missing: list[str] = []  # toolkits found not connected, in order
        succeeded = 0

        async def execute_read(call: ToolCall) -> ToolResult:
            nonlocal succeeded
            spec = specs.get(call.slug)
            if user_id is None or spec is None or spec.write or is_write(call.slug):
                return ToolResult(ok=False, error="not allowed")
            async with rec.span(
                "tool.read", user_id=user_id, tool_slug=call.slug, toolkit=spec.toolkit
            ) as s:
                try:
                    result = await tool_gateway.execute(user_id, call)
                except ToolNotConnectedError as exc:
                    missing.append(exc.toolkit)
                    s.set(outcome="not_connected")
                    return ToolResult(ok=False, error="not connected")
                except ToolUnavailableError:
                    s.set(outcome="unavailable")
                    return ToolResult(ok=False, error="unavailable")
                except ToolError:
                    s.set(outcome="failed")
                    return ToolResult(ok=False, error="failed")
                s.set(outcome="ok" if result.ok else "failed")
            if result.ok:
                succeeded += 1
            return result

        try:
            async with rec.span("llm.plan", user_id=user_id) as s:
                context = state.get("tool_context")
                outcome = await planner.plan(
                    state["question"],
                    state.get("history", []),
                    list(specs.values()),
                    execute_read,
                    user_id,
                    # Only when set, so planners written before Phase 7 keep working.
                    **({"context": context} if context else {}),
                )
                s.set(rounds=outcome.rounds)
        except Exception:
            logger.warning("planner_raised")
            return {"plan": PlanOutcome(kind="docs")}
        logger.info("plan_done", kind=outcome.kind, tools_used=len(outcome.used_tools))
        if outcome.kind == "docs":
            return {"plan": outcome}
        if outcome.kind == "propose":
            call = outcome.proposal
            spec = specs.get(call.slug) if call is not None else None
            if call is None or spec is None or not spec.write or not is_write(call.slug):
                return {"plan": outcome, "result": _UNKNOWN_TOOL}
            return {
                "plan": outcome,
                "result": AgentResult(
                    text=render_proposal(call),
                    outcome="approval_needed",
                    proposal=call,
                    toolkit=spec.toolkit,
                ),
            }
        if missing and succeeded == 0:
            return {
                "plan": outcome,
                "result": AgentResult(
                    text=render_connect(missing[0]),
                    outcome="needs_connection",
                    toolkit=missing[0],
                ),
            }
        text = clean_text(outcome.text or "") or TOOLS_UNAVAILABLE_TEXT
        return {"plan": outcome, "result": AgentResult(text=text, outcome="tool_result")}

    async def retrieve(state: AgentState) -> dict[str, Any]:
        try:
            async with rec.span(
                "brain.search",
                user_id=state.get("user_id"),
                side="client",
                query_len=len(state["question"]),
            ) as s:
                try:
                    hits = await brain.search(state.get("user_id"), state["question"], search_limit)
                except BrainUnavailableError:
                    s.fail("brain_unavailable")
                    raise
                s.set(result_count=len(hits))
        except BrainUnavailableError:
            return {"chunks": [], "result": _UNAVAILABLE}
        unique = list({c.chunk_id: c for c in hits}.values())[:search_limit]
        if not unique:
            return {"chunks": [], "result": _NOT_FOUND}
        return {"chunks": unique}

    async def profile_node(state: AgentState) -> dict[str, Any]:
        profile = state["profile"]
        return {"result": AgentResult(text=render_profile(profile), outcome="answered")}

    async def answer(state: AgentState) -> dict[str, Any]:
        user_id = state.get("user_id")
        profile = state.get("profile")
        try:
            async with rec.span("llm.answer", user_id=user_id):
                draft = await answerer.answer(
                    state["question"],
                    state.get("history", []),
                    state["chunks"],
                    user_id,
                    # Only when set, so answerers written before the profile keep working.
                    **({"profile": profile.sentence()} if profile is not None else {}),
                )
        except Exception:
            logger.warning("answerer_failed")
            return {"draft": None}
        return {"draft": draft}

    async def check_citations(state: AgentState) -> dict[str, Any]:
        draft = state.get("draft")
        chunks = state["chunks"]
        if draft is None:
            return {"result": _NOT_FOUND}
        referenced = {n for n in extract_markers(draft.text) if 1 <= n <= len(chunks)}
        ids = list(dict.fromkeys(chunks[n - 1].chunk_id for n in sorted(referenced)))
        if not ids:
            return {"result": _NOT_FOUND}
        try:
            async with rec.span("brain.verify", user_id=state.get("user_id"), side="client") as s:
                try:
                    allowed = await brain.verify(state.get("user_id"), ids)
                except BrainUnavailableError:
                    s.fail("brain_unavailable")
                    raise
                s.set(result_count=len(allowed))
        except BrainUnavailableError:
            return {"result": _UNAVAILABLE}
        text, cited = apply_citations(draft.text, chunks, allowed)
        if not cited:
            return {"result": _NOT_FOUND}
        return {"draft": draft.model_copy(update={"text": text}), "cited": cited}

    async def format_node(state: AgentState) -> dict[str, Any]:
        draft = state["draft"]
        cited = state["cited"]
        assert draft is not None
        return {
            "result": AgentResult(
                text=format_reply(draft.text, cited),
                outcome="answered",
                cited_chunk_ids=[c.chunk_id for c in cited],
            )
        }

    def done_or(next_node: str) -> Any:
        def route(state: AgentState) -> str:
            return END if "result" in state else next_node

        return route

    def after_history(state: AgentState) -> str:
        use_tools = bool(state.get("tools")) and planner is not None and tool_gateway is not None
        if use_tools:
            return "plan"
        if state.get("profile") is not None and is_about_self(state["question"]):
            return "profile"
        return "retrieve"

    g: StateGraph[AgentState] = StateGraph(AgentState)
    g.add_node("filter_history", filter_history)
    g.add_node("plan", plan)
    g.add_node("profile", profile_node)
    g.add_node("retrieve", retrieve)
    g.add_node("answer", answer)
    g.add_node("check_citations", check_citations)
    g.add_node("format", format_node)
    g.add_edge(START, "filter_history")
    g.add_conditional_edges("filter_history", after_history, ["plan", "profile", "retrieve"])
    g.add_edge("profile", END)
    g.add_conditional_edges("plan", done_or("retrieve"), ["retrieve", END])
    g.add_conditional_edges("retrieve", done_or("answer"), ["answer", END])
    g.add_edge("answer", "check_citations")
    g.add_conditional_edges("check_citations", done_or("format"), ["format", END])
    g.add_edge("format", END)
    return g.compile()


async def answer_question(
    graph: Any,
    *,
    user_id: UUID | None,
    question: str,
    history: Sequence[HistoryTurn],
    tools: Sequence[ToolSpec] = (),
    tool_context: str | None = None,
    profile: UserProfile | None = None,
) -> AgentResult:
    state: AgentState = {
        "user_id": user_id,
        "question": question,
        "history": list(history),
        "tools": list(tools),
    }
    if tool_context:
        state["tool_context"] = tool_context
    if profile is not None:
        state["profile"] = profile
    final = await graph.ainvoke(state)
    result = final.get("result")
    if not isinstance(result, AgentResult):
        return _NOT_FOUND
    plan = final.get("plan")
    if plan is not None and plan.used_tools:
        return result.model_copy(update={"tools_used": len(plan.used_tools)})
    return result
