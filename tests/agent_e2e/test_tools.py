"""Tools end to end: /tool, /connect, approval buttons, at-most-once execution, audit rows.

The handler runs with the real SQL stores as agent_service, the fake tool gateway and the fake
planner (tools are reached through /tool only). There is no Telegram: the preview message gets a
synthetic id and the test presses buttons on it.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from agent.ports import (
    ACTION_REJECTED_TEXT,
    ACTION_UNAVAILABLE_TEXT,
    BAD_TOOL_ARGS_TEXT,
    TOOLS_NOT_ALLOWED_TEXT,
    UNKNOWN_TOOL_TEXT,
)
from cb_common.chat import OutboundReply

from .support import MARKS, Rig, Stack

pytestmark = MARKS

ISSUE = "GITHUB_CREATE_AN_ISSUE"
ISSUE_ARGS = '{"owner": "acme", "repo": "demo", "title": "E2E marker title"}'
WRITE = f"/tool {ISSUE} {ISSUE_ARGS}"
READ = '/tool GITHUB_LIST_REPOSITORY_ISSUES {"owner": "acme", "repo": "demo"}'


async def propose(rig: Rig, ext: str, user_id: uuid.UUID) -> tuple[OutboundReply, str]:
    """Connect GitHub for the user, propose the write; returns (preview, preview message id)."""
    rig.gateway.connect_now(user_id, "github")
    replies = await rig.send(ext, WRITE)
    preview = rig.preview(replies)
    assert "E2E marker title" in preview.text and "acme" in preview.text
    assert rig.executions() == 0
    return preview, rig.preview_id(preview)


def edits(replies: list[OutboundReply], message_id: str) -> list[OutboundReply]:
    return [r for r in replies if r.edit_message_id == message_id]


def results(replies: list[OutboundReply]) -> list[OutboundReply]:
    return [r for r in replies if r.edit_message_id is None]


# --- who may use tools ------------------------------------------------------------------------


async def test_unlinked_user_gets_no_tools(rig: Rig) -> None:
    ext = rig.new_ext()
    for body in (READ, WRITE, "/connect github", "/connections", "/disconnect github"):
        assert await rig.say(ext, body) == TOOLS_NOT_ALLOWED_TEXT
    assert rig.executions() == 0


async def test_pending_user_gets_no_tools(rig: Rig) -> None:
    user_id = await rig.make_user("pending")
    ext = rig.new_ext()
    code = await rig.make_code(user_id)
    assert (await rig.say(ext, f"/link {code}")).startswith("Linked to ")
    rig.gateway.connect_now(user_id, "github")
    assert await rig.say(ext, READ) == TOOLS_NOT_ALLOWED_TEXT
    assert await rig.say(ext, WRITE) == TOOLS_NOT_ALLOWED_TEXT
    assert rig.executions() == 0


async def test_unlinked_button_press_is_unavailable(rig: Rig) -> None:
    from agent.approvals import encode

    ext = rig.new_ext()
    replies = await rig.press(ext, "900", encode("approve", uuid.uuid4()))
    assert [r.text for r in replies] == [ACTION_UNAVAILABLE_TEXT]
    assert replies[0].edit_message_id == "900" and replies[0].buttons is None
    assert rig.executions() == 0


# --- connecting -------------------------------------------------------------------------------


async def test_not_connected_gives_a_connect_reply_then_the_read_works(rig: Rig) -> None:
    ext = await rig.link("alice")
    user_id = rig.user_id("alice")
    replies = await rig.send(ext, READ)
    assert len(replies) == 1 and "GitHub" in replies[0].text  # fake mode connects at once
    assert (user_id, "github") in rig.gateway.connected
    again = await rig.send(ext, READ)
    assert len(again) == 1
    assert "#" in again[0].text  # issues render as "#n title [state]"
    assert again[0].kind != "approval" and not again[0].buttons


async def test_connect_reply_carries_a_url_button(rig: Rig) -> None:
    url = "https://connect.example.test/authorize/abc"

    async def connect(user_id: uuid.UUID, toolkit: str) -> str | None:
        return url

    rig.gateway.connect = connect  # type: ignore[method-assign]
    ext = await rig.link("alice")
    replies = await rig.send(ext, READ)
    assert len(replies) == 1 and replies[0].buttons is not None
    assert [b.url for row in replies[0].buttons for b in row] == [url]
    assert "GitHub" in replies[0].buttons[0][0].text or "GitHub" in replies[0].text


async def test_connect_connections_and_disconnect_commands(rig: Rig) -> None:
    ext = await rig.link("alice")
    user_id = rig.user_id("alice")
    before = len(await rig.audit("gmail"))
    assert "Gmail: not connected" in await rig.say(ext, "/connections")
    assert "Gmail" in await rig.say(ext, "/connect gmail")
    assert (user_id, "gmail") in rig.gateway.connected
    assert "Gmail: connected" in await rig.say(ext, "/connections")
    await rig.say(ext, "/disconnect gmail")
    assert (user_id, "gmail") not in rig.gateway.connected
    actions = [a for a, _ in await rig.audit("gmail")][before:]
    assert actions == ["tool.connect", "tool.disconnect"]


# --- reads and bad input ----------------------------------------------------------------------


async def test_read_executes_without_approval(rig: Rig) -> None:
    ext = await rig.link("alice")
    rig.gateway.connect_now(rig.user_id("alice"), "github")
    replies = await rig.send(ext, READ)
    assert len(replies) == 1
    assert replies[0].kind != "approval" and not replies[0].buttons
    assert rig.executions() == 0  # the fake logs writes only; nothing was proposed


async def test_unknown_slug_and_bad_arguments(rig: Rig) -> None:
    ext = await rig.link("alice")
    rig.gateway.connect_now(rig.user_id("alice"), "github")
    assert await rig.say(ext, '/tool GITHUB_DELETE_A_REPOSITORY {"owner": "acme"}') == (
        UNKNOWN_TOOL_TEXT
    )
    assert await rig.say(ext, f"/tool {ISSUE} not-json") == BAD_TOOL_ARGS_TEXT
    assert await rig.say(ext, f"/tool {ISSUE} [1, 2]") == BAD_TOOL_ARGS_TEXT
    assert rig.executions() == 0


# --- writes: approve, reject, and everything that must not execute ----------------------------


async def test_write_waits_then_approve_runs_exactly_once(rig: Rig) -> None:
    ext = await rig.link("alice")
    user_id = rig.user_id("alice")
    preview, mid = await propose(rig, ext, user_id)
    action_id = rig.action_id(preview)
    assert preview.reply_to is not None and preview.conversation_ref == ext
    assert (await rig.pending_row(action_id))[0] == "pending"

    replies = await rig.press(ext, mid, rig.button_data(preview, "Approve"))
    [edit] = edits(replies, mid)
    assert "Approved" in edit.text and edit.buttons is None
    [result] = results(replies)
    assert result.reply_to == mid and not result.buttons
    assert rig.executions(user_id, ISSUE) == 1

    status, arguments = await rig.pending_row(action_id)
    assert status == "executed" and arguments == {}
    audit = await rig.audit(str(action_id))
    assert [a for a, _ in audit] == ["tool.propose", "tool.approve", "tool.execute"]
    assert audit[2][1].get("ok") is True and audit[0][1].get("slug") == ISSUE
    assert all("E2E marker title" not in str(meta) for _, meta in audit)


async def test_reject_never_executes(rig: Rig) -> None:
    ext = await rig.link("alice")
    preview, mid = await propose(rig, ext, rig.user_id("alice"))
    action_id = rig.action_id(preview)

    replies = await rig.press(ext, mid, rig.button_data(preview, "Reject"))
    [edit] = edits(replies, mid)
    assert edit.text == ACTION_REJECTED_TEXT and edit.buttons is None
    assert rig.executions() == 0
    assert await rig.pending_row(action_id) is not None
    assert (await rig.pending_row(action_id))[1] == {}  # arguments cleared
    assert [a for a, _ in await rig.audit(str(action_id))] == ["tool.propose", "tool.reject"]

    # A late Approve on the rejected action does nothing.
    late = await rig.press(ext, mid, rig.button_data(preview, "Approve"))
    assert [r.text for r in late] == [ACTION_UNAVAILABLE_TEXT]
    assert rig.executions() == 0


async def test_double_press_is_unavailable_and_runs_once(rig: Rig) -> None:
    ext = await rig.link("alice")
    preview, mid = await propose(rig, ext, rig.user_id("alice"))
    approve = rig.button_data(preview, "Approve")

    await rig.press(ext, mid, approve)
    second = await rig.press(ext, mid, approve)
    assert [r.text for r in second] == [ACTION_UNAVAILABLE_TEXT]
    assert second[0].edit_message_id == mid and second[0].buttons is None
    reject_after = await rig.press(ext, mid, rig.button_data(preview, "Reject"))
    assert [r.text for r in reject_after] == [ACTION_UNAVAILABLE_TEXT]
    assert rig.executions() == 1


async def test_another_linked_user_cannot_press_alices_button(rig: Rig) -> None:
    alice = await rig.link("alice")
    bob = await rig.link("bob")
    rig.gateway.connect_now(rig.user_id("bob"), "github")
    preview, mid = await propose(rig, alice, rig.user_id("alice"))
    approve = rig.button_data(preview, "Approve")

    # Bob presses in his own chat, then claims to be in alice's conversation.
    for ref in (None, alice):
        replies = await rig.press(bob, mid, approve, conversation_ref=ref)
        assert [r.text for r in replies] == [ACTION_UNAVAILABLE_TEXT]
    assert rig.executions() == 0

    # The attempts did not consume it: alice can still approve, once, as herself.
    await rig.press(alice, mid, approve)
    assert rig.executions(rig.user_id("alice"), ISSUE) == 1
    assert rig.executions(rig.user_id("bob")) == 0


async def test_expired_action_is_unavailable(rig: Rig) -> None:
    ext = await rig.link("alice")
    preview, mid = await propose(rig, ext, rig.user_id("alice"))
    await rig.expire(rig.action_id(preview))

    replies = await rig.press(ext, mid, rig.button_data(preview, "Approve"))
    assert [r.text for r in replies] == [ACTION_UNAVAILABLE_TEXT]
    assert replies[0].edit_message_id == mid
    assert rig.executions() == 0


async def test_same_callback_delivered_twice_executes_once(rig: Rig) -> None:
    ext = await rig.link("alice")
    preview, mid = await propose(rig, ext, rig.user_id("alice"))
    approve = rig.button_data(preview, "Approve")
    key = f"e2e:{rig.tag}:redelivered-{uuid.uuid4().hex}"

    await rig.press(ext, mid, approve, dedupe_key=key)
    await rig.press(ext, mid, approve, dedupe_key=key)  # queue redelivery
    assert rig.executions() == 1


async def test_proposals_are_per_conversation(rig: Rig) -> None:
    """An approval id pressed from a different (unlinked) chat never executes."""
    ext = await rig.link("alice")
    preview, mid = await propose(rig, ext, rig.user_id("alice"))
    stranger = rig.new_ext()
    replies = await rig.press(stranger, mid, rig.button_data(preview, "Approve"))
    assert [r.text for r in replies] == [ACTION_UNAVAILABLE_TEXT]
    assert rig.executions() == 0


# --- privileges -------------------------------------------------------------------------------

TOOL_DENIED = [
    "UPDATE agent.pending_actions SET tool_slug = 'GMAIL_SEND_EMAIL'",
    "UPDATE agent.pending_actions SET user_id = gen_random_uuid()",
    "UPDATE agent.pending_actions SET toolkit = 'gmail'",
    "UPDATE agent.pending_actions SET channel = 'slack'",
    "UPDATE agent.pending_actions SET conversation_ref = 'x'",
    "UPDATE agent.pending_actions SET expires_at = now() + interval '1 day'",
    "UPDATE agent.tool_sessions SET user_id = gen_random_uuid()",
    "UPDATE control.audit_log SET action = 'x'",
    "DELETE FROM control.audit_log",
    "INSERT INTO control.audit_log (action) VALUES ('tool.approve')",
]


@pytest.mark.parametrize("statement", TOOL_DENIED)
async def test_agent_service_cannot_tamper_with_pending_actions(
    stack: Stack, statement: str
) -> None:
    with pytest.raises(DBAPIError) as caught:
        async with stack.agent_engine.begin() as conn:
            await conn.execute(text(statement))
    assert "permission denied" in str(caught.value).lower()


async def test_agent_service_can_flip_status_and_use_the_audit_function(stack: Stack) -> None:
    async with stack.agent_engine.begin() as conn:
        # Column-level UPDATE on exactly these columns; WHERE false touches no row.
        await conn.execute(
            text(
                "UPDATE agent.pending_actions SET status = 'failed', decided_at = now(), "
                "arguments = '{}' WHERE false"
            )
        )
        await conn.execute(text("SELECT id FROM agent.pending_actions WHERE false"))
        await conn.execute(text("UPDATE agent.tool_sessions SET session_id = 'x' WHERE false"))
    with pytest.raises(DBAPIError) as caught:  # only tool actions are accepted
        async with stack.agent_engine.begin() as conn:
            await conn.execute(
                text(
                    "SELECT control.record_tool_audit("
                    "gen_random_uuid(), 'user.disable', 'gmail', NULL, NULL, NULL)"
                )
            )
    assert "unsupported audit action" in str(caught.value).lower()
