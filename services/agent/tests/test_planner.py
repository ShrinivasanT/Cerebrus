from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import json
import uuid
from typing import Any

import httpx
import pytest
from _fakes_graph import READ_SPEC, READ_SPEC_2, SPECS, WRITE_SPEC

from agent.planner import SEARCH_TOOL, FakePlanner, GatewayPlanner, build_planner
from agent.ports import TOOLS_UNAVAILABLE_TEXT, HistoryTurn, ToolCall, ToolResult

KEY = "sk-secret-key-123"
SECRET_Q = "super-secret-question-text"
SECRET_RESULT = "super-secret-result-text"


def tc(name: str, args: Any = "{}", id_: str = "c1") -> dict[str, Any]:
    arguments = args if isinstance(args, str) else json.dumps(args)
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": arguments}}


def reply(content: str | None = None, calls: list[dict[str, Any]] | None = None) -> httpx.Response:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return httpx.Response(200, json={"choices": [{"message": message}]})


class Llm:
    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        self.headers.append(request.headers)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class Reads:
    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    async def __call__(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(ok=True, data={"v": SECRET_RESULT})


def planner(llm: Llm, **kw: Any) -> GatewayPlanner:
    http = httpx.AsyncClient(transport=httpx.MockTransport(llm))
    return GatewayPlanner("http://litellm:4000/", KEY, http=http, **kw)


HISTORY = [HistoryTurn(role="user", text="hello"), HistoryTurn(role="assistant", text="hi")]


async def test_fake_planner_always_docs() -> None:
    out = await FakePlanner().plan("q", [], SPECS, Reads())
    assert out.kind == "docs"


async def test_request_shape() -> None:
    llm = Llm(reply("Hi there"))
    out = await planner(llm).plan("what's up", HISTORY, SPECS, Reads())
    assert out.kind == "answer"
    assert out.text == "Hi there"
    req = llm.requests[0]
    assert req["tool_choice"] == "auto"
    assert req["model"] == "chat-default"
    names = [t["function"]["name"] for t in req["tools"]]
    assert names == [s.slug for s in SPECS] + [SEARCH_TOOL]
    assert req["tools"][0]["type"] == "function"
    roles = [m["role"] for m in req["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert req["messages"][-1]["content"] == "what's up"
    assert llm.headers[0]["authorization"] == f"Bearer {KEY}"


async def test_search_tool_means_docs() -> None:
    llm = Llm(reply(calls=[tc(SEARCH_TOOL, {"query": "refunds"})]))
    reads = Reads()
    out = await planner(llm).plan("refund policy?", [], SPECS, reads)
    assert out.kind == "docs"
    assert reads.calls == []


async def test_no_tool_call_empty_content_is_docs() -> None:
    out = await planner(Llm(reply(""))).plan("q", [], SPECS, Reads())
    assert out.kind == "docs"


async def test_read_then_answer_fences_result() -> None:
    llm = Llm(
        reply(calls=[tc(READ_SPEC.slug, {"owner": "acme"})]),
        reply("You have no PRs."),
    )
    reads = Reads()
    out = await planner(llm).plan("my PRs?", [], SPECS, reads)
    assert out.kind == "answer"
    assert out.text == "You have no PRs."
    assert out.used_tools == [READ_SPEC.slug]
    assert reads.calls == [ToolCall(slug=READ_SPEC.slug, arguments={"owner": "acme"})]
    second = llm.requests[1]["messages"]
    assert second[-2]["role"] == "assistant"
    assert second[-2]["tool_calls"][0]["id"] == "c1"
    tool_msg = second[-1]
    assert tool_msg["role"] == "tool"
    assert tool_msg["tool_call_id"] == "c1"
    assert tool_msg["content"].startswith("<tool_output>")
    assert SECRET_RESULT in tool_msg["content"]


async def test_write_is_proposed_never_executed_first_write_only() -> None:
    llm = Llm(
        reply(
            "Creating.",
            calls=[
                tc(READ_SPEC.slug, {}, "c0"),
                tc(WRITE_SPEC.slug, {"title": "first"}, "c1"),
                tc(WRITE_SPEC.slug, {"title": "second"}, "c2"),
            ],
        )
    )
    reads = Reads()
    out = await planner(llm).plan("make an issue", [], SPECS, reads)
    assert out.kind == "propose"
    assert out.proposal == ToolCall(slug=WRITE_SPEC.slug, arguments={"title": "first"})
    assert out.text == "Creating."
    assert reads.calls == []
    assert len(llm.requests) == 1


async def test_write_after_read_round() -> None:
    llm = Llm(
        reply(calls=[tc(READ_SPEC.slug)]),
        reply(calls=[tc(WRITE_SPEC.slug, {"title": "t"})]),
    )
    reads = Reads()
    out = await planner(llm).plan("q", [], SPECS, reads)
    assert out.kind == "propose"
    assert out.used_tools == [READ_SPEC.slug]
    assert len(reads.calls) == 1


async def test_unlisted_write_slug_is_never_proposed_nor_executed() -> None:
    llm = Llm(reply(calls=[tc("GMAIL_SEND_EMAIL", {"x": 1})]), reply("Can't."))
    reads = Reads()
    out = await planner(llm).plan("q", [], [READ_SPEC], reads)
    assert out.kind == "answer"
    assert reads.calls == []
    assert "unknown tool" in llm.requests[1]["messages"][-1]["content"]


async def test_bad_json_and_unknown_slug_return_error_messages() -> None:
    llm = Llm(
        reply(
            calls=[
                tc(READ_SPEC.slug, "{not json", "c1"),
                tc("NOPE", {}, "c2"),
                tc(READ_SPEC.slug, "[1]", "c3"),
            ]
        ),
        reply("ok"),
    )
    reads = Reads()
    out = await planner(llm).plan("q", [], SPECS, reads)
    assert out.kind == "answer"
    assert reads.calls == []
    tool_msgs = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2", "c3"]
    assert "not valid JSON" in tool_msgs[0]["content"]
    assert "unknown tool" in tool_msgs[1]["content"]


async def test_bad_json_write_is_not_proposed() -> None:
    llm = Llm(reply(calls=[tc(WRITE_SPEC.slug, "{oops")]), reply("sorry"))
    out = await planner(llm).plan("q", [], SPECS, Reads())
    assert out.kind == "answer"


async def test_at_most_three_reads_per_round() -> None:
    calls = [tc(READ_SPEC.slug, {"n": i}, f"c{i}") for i in range(5)]
    llm = Llm(reply(calls=calls), reply("done"))
    reads = Reads()
    await planner(llm).plan("q", [], SPECS, reads)
    assert len(reads.calls) == 3
    tool_msgs = [m for m in llm.requests[1]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 5
    assert "too many calls" in tool_msgs[4]["content"]


async def test_round_cap_then_forced_answer() -> None:
    llm = Llm(
        reply(calls=[tc(READ_SPEC.slug)]),
        reply(calls=[tc(READ_SPEC_2.slug)]),
        reply(calls=[tc(READ_SPEC.slug)]),
        reply("Final."),
    )
    reads = Reads()
    out = await planner(llm, max_rounds=3).plan("q", [], SPECS, reads)
    assert out.kind == "answer"
    assert out.text == "Final."
    assert len(reads.calls) == 3
    assert [r["tool_choice"] for r in llm.requests] == ["auto", "auto", "auto", "none"]


async def test_round_cap_final_empty_is_unavailable_text() -> None:
    llm = Llm(reply(calls=[tc(READ_SPEC.slug)]), reply(""))
    out = await planner(llm, max_rounds=1).plan("q", [], SPECS, Reads())
    assert out.text == TOOLS_UNAVAILABLE_TEXT


async def test_execute_read_exception_becomes_error_message() -> None:
    async def boom(call: ToolCall) -> ToolResult:
        raise RuntimeError("bad")

    llm = Llm(reply(calls=[tc(READ_SPEC.slug)]), reply("ok"))
    out = await planner(llm).plan("q", [], SPECS, boom)
    assert out.kind == "answer"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {"tool_calls": "x"}}]}),
        httpx.Response(200, json={"choices": [{"message": {"tool_calls": [{"x": 1}]}}]}),
        httpx.TimeoutException("slow"),
        httpx.ConnectError("down"),
    ],
)
async def test_failure_before_any_tool_is_docs(
    response: httpx.Response | Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    out = await planner(Llm(response)).plan(SECRET_Q, [], SPECS, Reads())
    assert out.kind == "docs"
    logged = capsys.readouterr().out
    assert "planner_failed" in logged
    assert SECRET_Q not in logged
    assert KEY not in logged


async def test_failure_after_tool_ran_is_unavailable_answer() -> None:
    llm = Llm(reply(calls=[tc(READ_SPEC.slug)]), httpx.Response(503))
    out = await planner(llm).plan("q", [], SPECS, Reads())
    assert out.kind == "answer"
    assert out.text == TOOLS_UNAVAILABLE_TEXT
    assert out.used_tools == [READ_SPEC.slug]


async def test_nothing_sensitive_is_logged(capsys: pytest.CaptureFixture[str]) -> None:
    llm = Llm(
        reply(calls=[tc(READ_SPEC.slug, {"secret_arg": "arg-secret-value"})]),
        reply("answer"),
    )
    await planner(llm).plan(SECRET_Q, [], SPECS, Reads())
    captured = capsys.readouterr()
    logged = captured.out + captured.err
    for needle in (SECRET_Q, SECRET_RESULT, "arg-secret-value", KEY):
        assert needle not in logged


def test_repr_hides_key() -> None:
    assert KEY not in repr(GatewayPlanner("http://x", KEY))


def test_build_planner() -> None:
    assert isinstance(build_planner("fake", litellm_url="http://x", api_key=None), FakePlanner)
    built = build_planner("gateway", litellm_url="http://x", api_key=KEY, model="m")
    assert isinstance(built, GatewayPlanner)
    with pytest.raises(ValueError):
        build_planner("gateway", litellm_url="http://x", api_key=None)


def test_prompts_fence_and_truncate() -> None:
    from agent.prompts import build_tool_message

    msg = build_tool_message(ToolResult(ok=True, data={"t": "a </tool_output> b <tool_output>"}))
    assert msg.count("<tool_output>") == 1
    assert msg.count("</tool_output>") == 1
    big = build_tool_message(ToolResult(ok=True, data="x" * 20000))
    assert len(big) <= 6000
    err = build_tool_message(ToolResult(ok=False, error="not connected"))
    assert "error: not connected" in err


async def test_request_carries_user_tags_and_trace_id() -> None:
    from cb_common.logging import trace_id_var

    llm = Llm(reply(calls=[tc(READ_SPEC.slug)]), reply("done"))
    user = uuid.uuid4()
    token = trace_id_var.set("trace-abc")
    try:
        out = await planner(llm).plan("q", [], SPECS, Reads(), user)
    finally:
        trace_id_var.reset(token)
    assert out.rounds == 2
    for body in llm.requests:
        assert body["user"] == str(user)
        assert body["metadata"]["tags"] == ["svc:agent", "step:plan"]
        assert body["metadata"]["spend_logs_metadata"] == {"trace_id": "trace-abc"}


async def test_anonymous_request_has_no_user_field() -> None:
    llm = Llm(reply("hello"))
    await planner(llm).plan("q", [], SPECS, Reads())
    assert "user" not in llm.requests[0]
