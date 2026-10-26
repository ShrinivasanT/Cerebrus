"""/tool, /connect, /connections, /disconnect and the /help additions."""

from __future__ import annotations

import pytest

from agent.approvals import decode
from agent.commands import HELP_TEXT, TOOLS_HELP_TEXT
from agent.ports import (
    BAD_TOOL_ARGS_TEXT,
    TOOLS_NOT_ALLOWED_TEXT,
    TOOLS_UNAVAILABLE_TEXT,
    UNKNOWN_TOOL_TEXT,
    LinkedUser,
    ToolCall,
)
from agent.testing import USER, FakeStores, Recorder, StubToolGateway, make_msg
from agent.tool_formatting import render_proposal
from agent.tools.catalog import GITHUB


@pytest.fixture
def alice(stores: FakeStores) -> LinkedUser:
    stores.identities.add_link("telegram", "1001", USER)
    return USER


async def _say(handler, rec: Recorder, text: str):  # type: ignore[no-untyped-def]
    await handler.handle(make_msg(text), rec.publish)
    return rec.replies[-1]


@pytest.mark.parametrize(
    "text",
    ["/tool GITHUB_LIST_PULL_REQUESTS {}", "/connect github", "/connections", "/disconnect github"],
)
@pytest.mark.parametrize("status", [None, "pending", "disabled"])
async def test_tool_commands_need_a_linked_active_user(
    make_tool_handler, rec: Recorder, stores: FakeStores, text: str, status: str | None
) -> None:
    if status is not None:
        stores.identities.add_link(
            "telegram", "1001", LinkedUser(user_id=USER.user_id, email="p@x.test", status=status)
        )
    reply = await _say(make_tool_handler(), rec, text)
    assert reply.text == TOOLS_NOT_ALLOWED_TEXT
    assert stores.audit.records == []


async def test_tool_commands_without_tools_configured(
    make_handler, rec: Recorder, alice: LinkedUser
) -> None:
    reply = await _say(make_handler(), rec, "/connections")
    assert reply.text == TOOLS_NOT_ALLOWED_TEXT


async def test_help_lists_tool_commands_only_when_configured(
    make_handler, make_tool_handler, rec: Recorder
) -> None:
    assert (await _say(make_handler(), rec, "/help")).text == HELP_TEXT
    text = (await _say(make_tool_handler(), rec, "/help")).text
    assert text == HELP_TEXT + TOOLS_HELP_TEXT
    for name in ("/tool", "/connect", "/connections", "/disconnect"):
        assert name in text


async def test_tool_read_executes_and_renders(
    make_tool_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway
) -> None:
    gateway.connected.add((USER.user_id, GITHUB))
    reply = await _say(
        make_tool_handler(), rec, '/tool github_list_repository_issues {"owner":"a","repo":"b"}'
    )
    assert reply.kind == "answer"
    assert gateway.executed == [
        (
            USER.user_id,
            ToolCall(slug="GITHUB_LIST_REPOSITORY_ISSUES", arguments={"owner": "a", "repo": "b"}),
        )
    ]


async def test_tool_read_not_connected_gives_connect_button(
    make_tool_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway
) -> None:
    reply = await _say(make_tool_handler(), rec, "/tool GITHUB_LIST_PULL_REQUESTS {}")
    assert reply.buttons is not None
    assert reply.buttons[0][0].text == "Connect GitHub"
    assert gateway.executed == []


async def test_tool_read_unavailable(
    make_tool_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway
) -> None:
    gateway.unavailable = True
    reply = await _say(make_tool_handler(), rec, "/tool GITHUB_LIST_PULL_REQUESTS {}")
    assert reply.text == TOOLS_UNAVAILABLE_TEXT


@pytest.mark.parametrize("slug", ["NOPE", "GMAIL_DELETE_EVERYTHING", "github_list_pull_requestsx"])
async def test_tool_unknown_slug(
    make_tool_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway, slug: str
) -> None:
    reply = await _say(make_tool_handler(), rec, f"/tool {slug} {{}}")
    assert reply.text == UNKNOWN_TOOL_TEXT
    assert gateway.executed == []


async def test_tool_disabled_toolkit_is_unknown(
    make_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway
) -> None:
    from agent.handler import HandlerConfig

    handler = make_handler(HandlerConfig(toolkits=("gmail",)), gateway)
    reply = await _say(handler, rec, "/tool GITHUB_LIST_PULL_REQUESTS {}")
    assert reply.text == UNKNOWN_TOOL_TEXT


@pytest.mark.parametrize(
    "raw",
    [
        "/tool",
        "/tool GITHUB_LIST_PULL_REQUESTS [1]",
        "/tool GITHUB_LIST_PULL_REQUESTS nope",
        '/tool GITHUB_LIST_PULL_REQUESTS "s"',
    ],
)
async def test_tool_bad_args(
    make_tool_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway, raw: str
) -> None:
    reply = await _say(make_tool_handler(), rec, raw)
    assert reply.text == BAD_TOOL_ARGS_TEXT
    assert gateway.executed == []


async def test_tool_without_arguments_means_empty_object(
    make_tool_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway
) -> None:
    gateway.connected.add((USER.user_id, GITHUB))
    await _say(make_tool_handler(), rec, "/tool GITHUB_LIST_PULL_REQUESTS")
    assert gateway.executed[0][1].arguments == {}


async def test_tool_write_is_held_for_approval(
    make_tool_handler,
    rec: Recorder,
    alice: LinkedUser,
    gateway: StubToolGateway,
    stores: FakeStores,
) -> None:
    call = ToolCall(
        slug="GITHUB_CREATE_AN_ISSUE", arguments={"owner": "a", "repo": "b", "title": "T1"}
    )
    reply = await _say(
        make_tool_handler(),
        rec,
        '/tool GITHUB_CREATE_AN_ISSUE {"owner":"a","repo":"b","title":"T1"}',
    )
    assert reply.kind == "approval"
    assert reply.text == render_proposal(call)
    assert gateway.executed == []
    (action,) = stores.pending.actions.values()
    assert action.call == call
    assert reply.buttons is not None
    data = reply.buttons[0][0].callback_data
    assert data is not None
    decoded = decode(data)
    assert decoded is not None
    assert decoded[1] == action.id
    assert stores.audit.actions() == ["tool.propose"]


async def test_connect_url_and_audit(
    make_tool_handler, rec: Recorder, alice: LinkedUser, stores: FakeStores
) -> None:
    reply = await _say(make_tool_handler(), rec, "/connect GitHub")
    assert reply.buttons is not None
    assert reply.buttons[0][0].url == "https://connect.example.test/auth"
    assert stores.audit.actions() == ["tool.connect"]
    assert stores.audit.records[0]["toolkit"] == "github"


async def test_connect_now_and_unknown_toolkit(
    make_tool_handler, rec: Recorder, alice: LinkedUser, gateway: StubToolGateway
) -> None:
    gateway.connect_url = None
    handler = make_tool_handler()
    assert (await _say(handler, rec, "/connect gmail")).text == "Connected Gmail. Ask again."
    usage = await _say(handler, rec, "/connect slack")
    assert usage.text.startswith("Usage: /connect")
    assert (await _say(handler, rec, "/connect")).text.startswith("Usage: /connect")


async def test_connect_unavailable_is_not_audited(
    make_tool_handler,
    rec: Recorder,
    alice: LinkedUser,
    gateway: StubToolGateway,
    stores: FakeStores,
) -> None:
    gateway.unavailable = True
    assert (await _say(make_tool_handler(), rec, "/connect gmail")).text == TOOLS_UNAVAILABLE_TEXT
    assert stores.audit.records == []


async def test_connections_and_disconnect(
    make_tool_handler,
    rec: Recorder,
    alice: LinkedUser,
    gateway: StubToolGateway,
    stores: FakeStores,
) -> None:
    gateway.connected.add((USER.user_id, "gmail"))
    handler = make_tool_handler()
    text = (await _say(handler, rec, "/connections")).text
    assert "Gmail: connected" in text
    assert "GitHub: not connected" in text
    assert (await _say(handler, rec, "/disconnect gmail")).text == "Disconnected Gmail."
    assert (await _say(handler, rec, "/disconnect gmail")).text == "Gmail was not connected."
    assert stores.audit.actions() == ["tool.disconnect", "tool.disconnect"]
    assert [r["ok"] for r in stores.audit.records] == [True, False]
    assert (await _say(handler, rec, "/disconnect")).text.startswith("Usage: /disconnect")
