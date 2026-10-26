"""Spans: names, nesting and attributes; none of them carries text."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uuid

import pytest
from _fakes_graph import (
    READ_SPEC,
    SPECS,
    FakeBrain,
    FakeGateway,
    ScriptedAnswerer,
    ScriptedPlanner,
    make_chunk,
)
from _spans import RecordingSpans

from agent.approvals import decode
from agent.graph import answer_question, build_graph
from agent.handler import HandlerConfig, MessageHandler
from agent.ports import AgentResult, PlanOutcome, ToolCall, ToolNotConnectedError
from agent.testing import (
    USER,
    FakeRunner,
    FakeSessionFactory,
    FakeStores,
    Recorder,
    StubToolGateway,
    make_msg,
)
from agent.testing import (
    FakeBrain as HandlerBrain,
)
from agent.tools.catalog import ALL_TOOLKITS
from cb_common.spans import clean_attrs

SECRET = "super-secret-question"


def handler_with(
    spans: RecordingSpans,
    stores: FakeStores,
    runner: FakeRunner,
    gateway: StubToolGateway | None = None,
) -> MessageHandler:
    return MessageHandler(
        session_factory=FakeSessionFactory(),
        brain=HandlerBrain(),
        answerer=None,  # type: ignore[arg-type]
        config=HandlerConfig(toolkits=ALL_TOOLKITS),
        run_question=runner,
        stores_factory=stores.factory,
        tool_gateway=gateway,
        spans=spans,
    )


# --- agent.message / agent.callback --------------------------------------------------------


async def test_message_root_span(stores: FakeStores, runner: FakeRunner, rec: Recorder) -> None:
    stores.identities.add_link("telegram", "1001", USER)
    spans = RecordingSpans()
    await handler_with(spans, stores, runner).handle(make_msg(SECRET), rec.publish)
    root = spans.one("agent.message")
    assert root.parent_id is None
    assert root.user_id == USER.user_id
    assert root.attrs == {"outcome": "answered", "cited": 1, "linked": True, "tools_used": 0}


async def test_anonymous_and_command_messages(
    stores: FakeStores, runner: FakeRunner, rec: Recorder
) -> None:
    spans = RecordingSpans()
    handler = handler_with(spans, stores, runner)
    await handler.handle(make_msg("hello"), rec.publish)
    await handler.handle(make_msg("/whoami"), rec.publish)
    first, second = spans.named("agent.message")
    assert first.attrs["linked"] is False and first.user_id is None
    assert second.attrs["outcome"] == "command:whoami"


async def test_tools_used_comes_from_the_result(
    stores: FakeStores, runner: FakeRunner, rec: Recorder
) -> None:
    runner.result = AgentResult(text="ok", outcome="tool_result", tools_used=2)
    spans = RecordingSpans()
    await handler_with(spans, stores, runner).handle(make_msg("q"), rec.publish)
    assert spans.one("agent.message").attrs["tools_used"] == 2


async def test_rate_limited_message_is_a_span(
    stores: FakeStores, runner: FakeRunner, rec: Recorder
) -> None:
    spans = RecordingSpans()
    handler = MessageHandler(
        session_factory=FakeSessionFactory(),
        brain=HandlerBrain(),
        answerer=None,  # type: ignore[arg-type]
        config=HandlerConfig(rate_limit_per_minute=1),
        run_question=runner,
        stores_factory=stores.factory,
        spans=spans,
    )
    await handler.handle(make_msg("a"), rec.publish)
    await handler.handle(make_msg("b"), rec.publish)
    assert [s.attrs["outcome"] for s in spans.named("agent.message")] == [
        "answered",
        "rate_limited",
    ]


async def test_duplicate_has_no_span(stores: FakeStores, runner: FakeRunner, rec: Recorder) -> None:
    spans = RecordingSpans()
    handler = handler_with(spans, stores, runner)
    msg = make_msg("q", key="telegram:dup")
    await handler.handle(msg, rec.publish)
    await handler.handle(msg, rec.publish)
    assert len(spans.named("agent.message")) == 1


async def test_callback_span_nests_tool_write(
    stores: FakeStores, runner: FakeRunner, rec: Recorder
) -> None:
    gateway = StubToolGateway()
    gateway.connected.add((USER.user_id, "github"))
    stores.identities.add_link("telegram", "1001", USER)
    spans = RecordingSpans()
    handler = handler_with(spans, stores, runner, gateway)
    await handler.handle(
        make_msg('/tool GITHUB_CREATE_AN_ISSUE {"title": "t"}', message_id="m1"), rec.publish
    )
    data = rec.replies[-1].buttons[0][0].callback_data  # type: ignore[index]
    assert data is not None and decode(data) is not None
    await handler.handle(
        make_msg("", message_id="m-p", kind="callback", callback_data=data), rec.publish
    )
    cb = spans.one("agent.callback")
    assert cb.parent_id is None
    assert cb.user_id == USER.user_id
    assert cb.attrs == {"decision": "approve", "outcome": "callback_executed"}
    write = spans.one("tool.write")
    assert write.parent_id == cb.span_id
    assert write.attrs == {
        "tool_slug": "GITHUB_CREATE_AN_ISSUE",
        "toolkit": "github",
        "outcome": "ok",
    }


async def test_unavailable_callback_still_has_outcome(
    stores: FakeStores, runner: FakeRunner, rec: Recorder
) -> None:
    stores.identities.add_link("telegram", "1001", USER)
    spans = RecordingSpans()
    handler = handler_with(spans, stores, runner, StubToolGateway())
    await handler.handle(make_msg("", kind="callback", callback_data="nonsense"), rec.publish)
    assert spans.one("agent.callback").attrs["outcome"] == "callback_unavailable"


# --- graph spans ---------------------------------------------------------------------------


async def run_graph(
    spans: RecordingSpans,
    *,
    brain: FakeBrain,
    planner: ScriptedPlanner | None = None,
    gateway: FakeGateway | None = None,
    user: uuid.UUID | None = None,
) -> AgentResult:
    graph = build_graph(
        brain,
        ScriptedAnswerer("Refunds take 14 days. [1]"),
        planner=planner,
        tool_gateway=gateway,
        spans=spans,
    )
    return await answer_question(
        graph, user_id=user, question=SECRET, history=[], tools=SPECS if planner else []
    )


async def test_documents_path_spans() -> None:
    chunk = make_chunk("Refunds take 14 days.")
    spans = RecordingSpans()
    user = uuid.uuid4()
    res = await run_graph(spans, brain=FakeBrain([chunk]), user=user)
    assert res.outcome == "answered"
    search = spans.one("brain.search")
    assert search.attrs == {"side": "client", "query_len": len(SECRET), "result_count": 1}
    assert search.user_id == user
    assert spans.one("llm.answer").user_id == user
    verify = spans.one("brain.verify")
    assert verify.attrs == {"side": "client", "result_count": 1}


async def test_search_failure_marks_the_span() -> None:
    spans = RecordingSpans()
    res = await run_graph(spans, brain=FakeBrain([], search_raises=True))
    assert res.outcome == "unavailable"
    assert spans.one("brain.search").error == "brain_unavailable"


async def test_plan_and_tool_read_spans() -> None:
    read = ToolCall(slug=READ_SPEC.slug, arguments={"owner": "acme"})
    planner = ScriptedPlanner(
        PlanOutcome(kind="answer", text="2 PRs", used_tools=[READ_SPEC.slug], rounds=2),
        reads=[read],
    )
    spans = RecordingSpans()
    user = uuid.uuid4()
    res = await run_graph(
        spans, brain=FakeBrain([]), planner=planner, gateway=FakeGateway(), user=user
    )
    assert res.outcome == "tool_result"
    assert res.tools_used == 1
    plan = spans.one("llm.plan")
    assert plan.attrs == {"rounds": 2}
    assert planner.user_ids == [user]
    tool = spans.one("tool.read")
    assert tool.parent_id == plan.span_id
    assert tool.attrs == {"tool_slug": READ_SPEC.slug, "toolkit": "github", "outcome": "ok"}


async def test_tool_read_not_connected_outcome() -> None:
    read = ToolCall(slug=READ_SPEC.slug, arguments={})
    planner = ScriptedPlanner(PlanOutcome(kind="answer", text="x"), reads=[read])
    gateway = FakeGateway(raises={READ_SPEC.slug: ToolNotConnectedError("github")})
    spans = RecordingSpans()
    await run_graph(spans, brain=FakeBrain([]), planner=planner, gateway=gateway, user=uuid.uuid4())
    assert spans.one("tool.read").attrs["outcome"] == "not_connected"


async def test_answerer_gets_the_user() -> None:
    answerer = ScriptedAnswerer("Refunds. [1]")
    chunk = make_chunk("Refunds take 14 days.")
    graph = build_graph(FakeBrain([chunk]), answerer)
    user = uuid.uuid4()
    await answer_question(graph, user_id=user, question="q", history=[])
    assert answerer.user_ids == [user]


@pytest.mark.parametrize("value", ["a" * 200, 5, True, None])
def test_span_attrs_stay_scalar_and_short(value: object) -> None:
    out = clean_attrs({"outcome": value, "question": SECRET})
    assert "question" not in out
    assert len(str(out.get("outcome", ""))) <= 64
