"""Tool policies (control.user_toolkit_access) applied to the message, /tool and Approve paths."""

from __future__ import annotations

import pytest

from agent.ports import (
    ACTION_UNAVAILABLE_TEXT,
    TOOLS_NOT_ALLOWED_TEXT,
    LinkedUser,
)
from agent.testing import USER, FakeRunner, FakeStores, Recorder, StubToolGateway, make_msg

READ_CMD = "/tool GITHUB_LIST_PULL_REQUESTS {}"
WRITE_CMD = (
    '/tool GITHUB_CREATE_AN_ISSUE {"owner":"acme","repo":"demo","title":"Login page is broken"}'
)


async def _propose(handler, rec: Recorder) -> str:  # type: ignore[no-untyped-def]
    await handler.handle(make_msg(WRITE_CMD, message_id="m1"), rec.publish)
    reply = rec.replies[-1]
    assert reply.kind == "approval"
    assert reply.buttons is not None
    data = reply.buttons[0][0].callback_data
    assert data is not None
    return data


def _press(data: str):  # type: ignore[no-untyped-def]
    return make_msg(
        "", ext="1001", chat="1001", message_id="m-preview", kind="callback", callback_data=data
    )


@pytest.fixture
def alice(stores: FakeStores, gateway: StubToolGateway) -> LinkedUser:
    stores.identities.add_link("telegram", "1001", USER)
    gateway.connected.add((USER.user_id, "github"))
    return USER


TOOLS_Q = "any new email, meetings or github issues?"  # names every toolkit


def _slugs(runner: FakeRunner) -> set[str]:
    return {t.slug for t in runner.tools_seen[-1]}


async def test_no_rules_keeps_read_and_write(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    await make_tool_handler().handle(make_msg(TOOLS_Q), rec.publish)
    assert {"GITHUB_CREATE_AN_ISSUE", "GITHUB_LIST_PULL_REQUESTS"} <= _slugs(runner)


async def test_none_removes_the_toolkit(
    make_tool_handler,
    rec: Recorder,
    runner: FakeRunner,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    stores.tool_access.set(USER.user_id, {"github": "none"})
    handler = make_tool_handler()
    await handler.handle(make_msg(TOOLS_Q), rec.publish)
    slugs = _slugs(runner)
    assert not any(s.startswith("GITHUB_") for s in slugs)
    assert "GMAIL_FETCH_EMAILS" in slugs  # other toolkits are untouched

    await handler.handle(make_msg(READ_CMD), rec.publish)
    assert rec.replies[-1].text == TOOLS_NOT_ALLOWED_TEXT
    await handler.handle(make_msg("/connect github"), rec.publish)
    assert rec.replies[-1].text == TOOLS_NOT_ALLOWED_TEXT
    assert gateway.executed == []


async def test_read_hides_writes_and_refuses_tool_writes(
    make_tool_handler,
    rec: Recorder,
    runner: FakeRunner,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    stores.tool_access.set(USER.user_id, {"github": "read"})
    handler = make_tool_handler()
    await handler.handle(make_msg(TOOLS_Q), rec.publish)
    slugs = _slugs(runner)
    assert "GITHUB_LIST_PULL_REQUESTS" in slugs
    assert "GITHUB_CREATE_AN_ISSUE" not in slugs
    assert "GMAIL_SEND_EMAIL" in slugs

    await handler.handle(make_msg(WRITE_CMD), rec.publish)
    assert rec.replies[-1].text == TOOLS_NOT_ALLOWED_TEXT
    assert stores.pending.actions == {}

    await handler.handle(make_msg(READ_CMD), rec.publish)  # reads still run
    assert [c.slug for _, c in gateway.executed] == ["GITHUB_LIST_PULL_REQUESTS"]


async def test_write_rule_allows_writes(
    make_tool_handler, rec: Recorder, stores: FakeStores, alice: LinkedUser
) -> None:
    stores.tool_access.set(USER.user_id, {"github": "write"})
    await _propose(make_tool_handler(), rec)
    assert len(stores.pending.actions) == 1


async def test_all_toolkits_denied_gives_documents_only(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, alice: LinkedUser
) -> None:
    stores.tool_access.set(
        USER.user_id, {"github": "none", "gmail": "none", "googlecalendar": "none"}
    )
    await make_tool_handler().handle(make_msg(TOOLS_Q), rec.publish)
    assert runner.tools_seen == [[]]


async def test_approve_rechecks_access_at_press_time(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    rec.replies.clear()

    stores.tool_access.set(USER.user_id, {"github": "read"})  # an admin changed the rule
    await handler.handle(_press(data), rec.publish)

    assert [r.text for r in rec.replies] == [ACTION_UNAVAILABLE_TEXT]
    assert rec.replies[0].edit_message_id == "m-preview"
    assert gateway.executed == []
    (action,) = stores.pending.actions.values()
    assert action.status == "failed"
    assert action.call.arguments == {}
    assert "tool.approve" not in stores.audit.actions()


async def test_approve_after_toolkit_removed_is_unavailable(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    rec.replies.clear()
    stores.tool_access.set(USER.user_id, {"github": "none"})
    await handler.handle(_press(data), rec.publish)
    assert [r.text for r in rec.replies] == [ACTION_UNAVAILABLE_TEXT]
    assert gateway.executed == []


async def test_reject_still_works_without_write_access(
    make_tool_handler, rec: Recorder, stores: FakeStores, alice: LinkedUser
) -> None:
    from agent.approvals import decode, encode

    handler = make_tool_handler()
    data = await _propose(handler, rec)
    decoded = decode(data)
    assert decoded is not None
    stores.tool_access.set(USER.user_id, {"github": "read"})
    await handler.handle(_press(encode("reject", decoded[1])), rec.publish)
    (action,) = stores.pending.actions.values()
    assert action.status == "rejected"
