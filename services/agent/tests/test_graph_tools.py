from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uuid

from _fakes_graph import (
    READ_SPEC,
    READ_SPEC_2,
    SPECS,
    WRITE_SPEC,
    FakeBrain,
    FakeGateway,
    ScriptedAnswerer,
    ScriptedPlanner,
    make_chunk,
)

from agent.graph import answer_question, build_graph
from agent.ports import (
    NOT_FOUND_TEXT,
    TOOLS_UNAVAILABLE_TEXT,
    UNKNOWN_TOOL_TEXT,
    AgentResult,
    PlanOutcome,
    ToolCall,
    ToolNotConnectedError,
    ToolResult,
    ToolUnavailableError,
)

USER = uuid.uuid4()
READ = ToolCall(slug=READ_SPEC.slug, arguments={"owner": "acme"})
WRITE = ToolCall(slug=WRITE_SPEC.slug, arguments={"owner": "acme", "repo": "demo", "title": "Hi"})


async def run(
    planner: ScriptedPlanner | None,
    gateway: FakeGateway | None,
    *,
    brain: FakeBrain | None = None,
    tools: list = SPECS,  # type: ignore[type-arg]
    user: uuid.UUID | None = USER,
) -> AgentResult:
    chunk = make_chunk("Refunds take 14 days.", title="Policy")
    graph = build_graph(
        brain or FakeBrain([chunk]),
        ScriptedAnswerer("Refunds take 14 days [1]."),
        planner=planner,
        tool_gateway=gateway,
    )
    return await answer_question(graph, user_id=user, question="q?", history=[], tools=tools)


async def test_docs_falls_through_to_phase4_path() -> None:
    planner = ScriptedPlanner(PlanOutcome(kind="docs"))
    res = await run(planner, FakeGateway())
    assert res.outcome == "answered"
    assert planner.calls == 1
    assert [t.slug for t in planner.tools_seen] == [s.slug for s in SPECS]


async def test_no_tools_never_plans() -> None:
    planner = ScriptedPlanner(PlanOutcome(kind="answer", text="x"))
    res = await run(planner, FakeGateway(), tools=[])
    assert res.outcome == "answered"
    assert planner.calls == 0


async def test_no_planner_or_gateway_never_plans() -> None:
    assert (await run(None, FakeGateway())).outcome == "answered"
    planner = ScriptedPlanner(PlanOutcome(kind="answer", text="x"))
    assert (await run(planner, None)).outcome == "answered"
    assert planner.calls == 0


async def test_answer_becomes_tool_result() -> None:
    planner = ScriptedPlanner(
        PlanOutcome(kind="answer", text="You have 2 PRs.\x00", used_tools=[READ.slug]),
        reads=[READ],
    )
    gw = FakeGateway({READ.slug: ToolResult(ok=True, data=[{"number": 1}])})
    res = await run(planner, gw, brain=FakeBrain([]))
    assert res == AgentResult(text="You have 2 PRs.", outcome="tool_result", tools_used=1)
    assert gw.executed == [(USER, READ)]


async def test_empty_answer_text_is_unavailable_text() -> None:
    res = await run(ScriptedPlanner(PlanOutcome(kind="answer", text=" ")), FakeGateway())
    assert res.text == TOOLS_UNAVAILABLE_TEXT
    assert res.outcome == "tool_result"


async def test_propose_write_needs_approval() -> None:
    planner = ScriptedPlanner(PlanOutcome(kind="propose", proposal=WRITE))
    gw = FakeGateway()
    res = await run(planner, gw)
    assert res.outcome == "approval_needed"
    assert res.proposal == WRITE
    assert res.toolkit == "github"
    assert "Approve this action?" in res.text
    assert "title: Hi" in res.text
    assert gw.executed == []


async def test_propose_unknown_slug_refused() -> None:
    bad = ToolCall(slug="GMAIL_DELETE_EVERYTHING", arguments={})
    res = await run(ScriptedPlanner(PlanOutcome(kind="propose", proposal=bad)), FakeGateway())
    assert res == AgentResult(text=UNKNOWN_TOOL_TEXT, outcome="tool_result")


async def test_propose_a_read_or_missing_call_refused() -> None:
    for proposal in (READ, None):
        planner = ScriptedPlanner(PlanOutcome(kind="propose", proposal=proposal))
        res = await run(planner, FakeGateway())
        assert res.text == UNKNOWN_TOOL_TEXT
        assert res.outcome == "tool_result"


async def test_propose_slug_not_in_allowed_tools_refused() -> None:
    planner = ScriptedPlanner(PlanOutcome(kind="propose", proposal=WRITE))
    res = await run(planner, FakeGateway(), tools=[READ_SPEC])
    assert res.text == UNKNOWN_TOOL_TEXT


async def test_execute_read_refuses_writes_and_unlisted_slugs() -> None:
    gw = FakeGateway()
    planner = ScriptedPlanner(
        PlanOutcome(kind="answer", text="done"),
        reads=[WRITE, ToolCall(slug="GMAIL_FETCH_EMAILS", arguments={}), READ],
    )
    await run(planner, gw, tools=[READ_SPEC, WRITE_SPEC])
    assert [r.ok for r in planner.read_results] == [False, False, True]
    assert planner.read_results[0].error == "not allowed"
    assert [c.slug for _, c in gw.executed] == [READ.slug]


async def test_execute_read_refuses_without_user() -> None:
    gw = FakeGateway()
    planner = ScriptedPlanner(PlanOutcome(kind="answer", text="x"), reads=[READ])
    await run(planner, gw, user=None)
    assert planner.read_results[0].ok is False
    assert gw.executed == []


async def test_not_connected_gives_needs_connection() -> None:
    gw = FakeGateway(raises={READ.slug: ToolNotConnectedError("github")})
    planner = ScriptedPlanner(
        PlanOutcome(kind="answer", text="Please connect.", used_tools=[READ.slug]), reads=[READ]
    )
    res = await run(planner, gw)
    assert planner.read_results[0] == ToolResult(ok=False, error="not connected")
    assert res.outcome == "needs_connection"
    assert res.toolkit == "github"
    assert res.text.endswith("GitHub")


async def test_not_connected_but_other_read_succeeded_is_tool_result() -> None:
    gw = FakeGateway(
        results={READ_SPEC_2.slug: ToolResult(ok=True, data=[])},
        raises={READ.slug: ToolNotConnectedError("github")},
    )
    other = ToolCall(slug=READ_SPEC_2.slug, arguments={})
    planner = ScriptedPlanner(PlanOutcome(kind="answer", text="Partial."), reads=[READ, other])
    res = await run(planner, gw)
    assert res == AgentResult(text="Partial.", outcome="tool_result")


async def test_unavailable_maps_to_error_result() -> None:
    gw = FakeGateway(raises={READ.slug: ToolUnavailableError("down")})
    planner = ScriptedPlanner(PlanOutcome(kind="answer", text="Sorry."), reads=[READ])
    res = await run(planner, gw)
    assert planner.read_results[0] == ToolResult(ok=False, error="unavailable")
    assert res.outcome == "tool_result"


async def test_planner_raising_falls_back_to_docs() -> None:
    res = await run(ScriptedPlanner(raises=True), FakeGateway())
    assert res.outcome == "answered"


async def test_docs_path_not_found_unchanged_with_tools() -> None:
    res = await run(ScriptedPlanner(), FakeGateway(), brain=FakeBrain([]))
    assert res.text == NOT_FOUND_TEXT
    assert res.outcome == "not_found"
