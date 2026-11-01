"""Tool paths of the handler: policy, proposals, and the approval-button callback."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from agent.approvals import decode, encode
from agent.ports import (
    ACTION_FAILED_TEXT,
    ACTION_REJECTED_TEXT,
    ACTION_UNAVAILABLE_TEXT,
    TOOLS_NOT_ALLOWED_TEXT,
    AgentResult,
    LinkedUser,
    ToolCall,
    UserProfile,
)
from agent.testing import (
    USER,
    FakeRunner,
    FakeSessionFactory,
    FakeStores,
    Recorder,
    StubToolGateway,
    make_msg,
)
from agent.tool_formatting import render_proposal
from cb_common.chat import OutboundReply

ISSUE = ToolCall(
    slug="GITHUB_CREATE_AN_ISSUE",
    arguments={"owner": "acme", "repo": "demo", "title": "Login page is broken"},
)
WRITE_CMD = (
    '/tool GITHUB_CREATE_AN_ISSUE {"owner":"acme","repo":"demo","title":"Login page is broken"}'
)
TOOLS_Q = "any new email, meetings or github issues?"  # names every toolkit
BOB = LinkedUser(user_id=uuid.uuid4(), email="bob@demo.test", status="active")


@pytest.fixture
def alice(stores: FakeStores, gateway: StubToolGateway) -> LinkedUser:
    stores.identities.add_link("telegram", "1001", USER)
    gateway.connected.add((USER.user_id, "github"))
    return USER


async def _propose(handler, rec: Recorder) -> str:  # type: ignore[no-untyped-def]
    """Send the write command; returns the pending action's callback id."""
    await handler.handle(make_msg(WRITE_CMD, message_id="m1"), rec.publish)
    reply = rec.replies[-1]
    assert reply.kind == "approval"
    assert reply.buttons is not None
    data = reply.buttons[0][0].callback_data
    assert data is not None
    return data


def _press(data: str, *, ext: str = "1001", chat: str = "1001", key: str | None = None):  # type: ignore[no-untyped-def]
    return make_msg(
        "", ext=ext, chat=chat, message_id="m-preview", kind="callback", callback_data=data, key=key
    )


# --- policy --------------------------------------------------------------------------------


async def test_active_linked_user_gets_tools(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    await make_tool_handler().handle(make_msg(TOOLS_Q), rec.publish)
    assert {t.slug for t in runner.tools_seen[0]} >= {
        "GITHUB_CREATE_AN_ISSUE",
        "GMAIL_FETCH_EMAILS",
    }


@pytest.mark.parametrize("status", [None, "pending", "disabled"])
async def test_unlinked_or_inactive_get_no_tools(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, status: str | None
) -> None:
    if status is not None:
        user = LinkedUser(user_id=uuid.uuid4(), email="p@x.test", status=status)
        stores.identities.add_link("telegram", "1001", user)
    handler = make_tool_handler()
    await handler.handle(make_msg(TOOLS_Q), rec.publish)
    await handler.handle(make_msg(WRITE_CMD), rec.publish)
    if status in (None,):
        assert runner.tools_seen == [[]]
    assert rec.replies[-1].text == TOOLS_NOT_ALLOWED_TEXT
    assert stores.pending.actions == {}


async def test_no_toolkits_or_no_gateway_is_phase_4(
    make_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser, gateway: StubToolGateway
) -> None:
    from agent.handler import HandlerConfig

    await make_handler(HandlerConfig(), gateway).handle(make_msg("q"), rec.publish)
    await make_handler(HandlerConfig(toolkits=("github",)), None).handle(make_msg("q"), rec.publish)
    assert runner.tools_seen == [[], []]


async def test_gateway_unavailable_falls_back_to_docs(
    make_tool_handler,
    rec: Recorder,
    runner: FakeRunner,
    alice: LinkedUser,
    gateway: StubToolGateway,
) -> None:
    gateway.unavailable = True
    await make_tool_handler().handle(make_msg(TOOLS_Q), rec.publish)
    assert runner.tools_seen == [[]]
    assert rec.replies[0].text == f"answer to {TOOLS_Q}"


# --- message path --------------------------------------------------------------------------


async def test_approval_needed_creates_pending_audits_and_offers_buttons(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, alice: LinkedUser
) -> None:
    runner.result = AgentResult(
        text="preview text", outcome="approval_needed", proposal=ISSUE, toolkit="github"
    )
    await make_tool_handler(approval_ttl_minutes=5).handle(make_msg("file a bug"), rec.publish)
    reply = rec.replies[0]
    assert reply.kind == "approval"
    assert reply.text == "preview text"
    assert reply.reply_to == "m1"
    (action,) = stores.pending.actions.values()
    assert (action.user_id, action.status, action.toolkit) == (USER.user_id, "pending", "github")
    assert action.call == ISSUE
    assert timedelta(minutes=4) < action.expires_at - datetime.now(UTC) <= timedelta(minutes=5)
    assert reply.buttons is not None
    assert [b.callback_data for b in reply.buttons[0]] == [
        encode("approve", action.id),
        encode("reject", action.id),
    ]
    assert stores.audit.actions() == ["tool.propose"]
    assert "arguments" not in stores.audit.records[0]
    # Remembered, so a follow-up ("change the title") can refer to the proposal.
    assert [(t.role, t.text) for *_, t in stores.memory.turns] == [
        ("user", "file a bug"),
        ("assistant", "preview text"),
    ]


async def test_approval_needed_for_unknown_slug_is_refused(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, alice: LinkedUser
) -> None:
    runner.result = AgentResult(
        text="x",
        outcome="approval_needed",
        proposal=ToolCall(slug="GMAIL_DELETE_EVERYTHING"),
        toolkit="gmail",
    )
    await make_tool_handler().handle(make_msg("q"), rec.publish)
    assert stores.pending.actions == {}
    assert rec.replies[0].buttons is None


async def test_needs_connection_gives_connect_button(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    runner.result = AgentResult(text="x", outcome="needs_connection", toolkit="gmail")
    await make_tool_handler().handle(make_msg("q"), rec.publish)
    reply = rec.replies[0]
    assert reply.buttons is not None
    button = reply.buttons[0][0]
    assert (button.text, button.url) == ("Connect Gmail", "https://connect.example.test/auth")


async def test_needs_connection_connected_at_once(
    make_tool_handler,
    rec: Recorder,
    runner: FakeRunner,
    alice: LinkedUser,
    gateway: StubToolGateway,
) -> None:
    gateway.connect_url = None
    runner.result = AgentResult(text="x", outcome="needs_connection", toolkit="gmail")
    await make_tool_handler().handle(make_msg("q"), rec.publish)
    assert rec.replies[0].text == "Connected Gmail. Ask again."
    assert rec.replies[0].buttons is None


async def test_tool_result_is_stored_and_reaches_the_follow_up(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    runner.result = AgentResult(text="Draft: Hi Ruchir, thanks but no.", outcome="tool_result")
    await handler.handle(make_msg("reply to Ruchir's email saying no thanks"), rec.publish)
    assert rec.replies[0].text == "Draft: Hi Ruchir, thanks but no."
    assert [(t.role, t.text) for *_, t in stores.memory.turns] == [
        ("user", "reply to Ruchir's email saying no thanks"),
        ("assistant", "Draft: Hi Ruchir, thanks but no."),
    ]
    await handler.handle(make_msg("yes"), rec.publish)
    _, question, history = runner.calls[-1]
    assert question == "yes"
    assert [t.text for t in history][-1] == "Draft: Hi Ruchir, thanks but no."
    assert _toolkits(runner) == {"gmail"}  # and the follow-up still gets the Gmail tools


async def test_needs_connection_is_not_stored(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, alice: LinkedUser
) -> None:
    runner.result = AgentResult(text="x", outcome="needs_connection", toolkit="gmail")
    await make_tool_handler().handle(make_msg("my mail"), rec.publish)
    assert stores.memory.turns == []


# --- profile ----------------------------------------------------------------------------------

PROFILE = UserProfile(
    email="alice@demo.test", name="Alice", roles=["member"], departments=["Engineering"]
)


async def test_linked_user_profile_reaches_the_graph_and_the_planner(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, alice: LinkedUser
) -> None:
    stores.profiles.profiles[USER.user_id] = PROFILE
    handler = make_tool_handler()
    await handler.handle(make_msg("what is our leave policy?"), rec.publish)
    await handler.handle(make_msg("any unread emails?"), rec.publish)
    assert runner.profiles_seen == [PROFILE, PROFILE]
    assert runner.contexts_seen[0] is None  # no tools, no planner context
    assert runner.contexts_seen[1] is not None and PROFILE.sentence() in runner.contexts_seen[1]


async def test_no_profile_for_unlinked_users_or_failed_lookups(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores
) -> None:
    handler = make_tool_handler()
    await handler.handle(make_msg("what is my role?"), rec.publish)  # not linked
    stores.identities.add_link("telegram", "1001", USER)
    stores.profiles.fail = True
    await handler.handle(make_msg("what is my role?"), rec.publish)
    assert runner.profiles_seen == [None, None]
    assert len(rec.replies) == 2  # a failed lookup never fails the message


# --- routing: tools only when the message needs them ----------------------------------------


def _toolkits(runner: FakeRunner, i: int = -1) -> set[str]:
    return {t.toolkit for t in runner.tools_seen[i]}


async def test_document_question_gets_no_tools(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    await make_tool_handler().handle(make_msg("What is our leave policy?"), rec.publish)
    assert runner.tools_seen == [[]]


async def test_only_the_named_toolkit_is_offered(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    await make_tool_handler().handle(make_msg("any unread emails?"), rec.publish)
    assert _toolkits(runner) == {"gmail"}


async def test_denied_toolkit_is_not_routed(
    make_tool_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, alice: LinkedUser
) -> None:
    stores.tool_access.set(USER.user_id, {"github": "none"})
    await make_tool_handler().handle(make_msg("list open PRs"), rec.publish)
    assert runner.tools_seen == [[]]


async def test_follow_up_reuses_the_last_toolkit(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    runner.result = AgentResult(text="2 events", outcome="tool_result")
    await handler.handle(make_msg("what meetings do I have today?"), rec.publish)
    await handler.handle(make_msg("and tomorrow?"), rec.publish)
    assert _toolkits(runner) == {"googlecalendar"}
    # Another conversation has no follow-up to continue.
    await handler.handle(make_msg("and tomorrow?", chat="2002"), rec.publish)
    assert runner.tools_seen[-1] == []


async def test_document_answer_ends_the_tool_follow_up(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    runner.result = AgentResult(text="3 emails", outcome="tool_result")
    await handler.handle(make_msg("check my inbox"), rec.publish)
    runner.result = None  # the planner handed over to documents: an ordinary answer
    await handler.handle(make_msg("and the first one?"), rec.publish)
    assert _toolkits(runner) == {"gmail"}
    await handler.handle(make_msg("and the second?"), rec.publish)
    assert runner.tools_seen[-1] == []


async def test_reset_forgets_the_follow_up(
    make_tool_handler, rec: Recorder, runner: FakeRunner, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    runner.result = AgentResult(text="3 emails", outcome="tool_result")
    await handler.handle(make_msg("check my inbox"), rec.publish)
    await handler.handle(make_msg("/reset"), rec.publish)
    await handler.handle(make_msg("and the first one?"), rec.publish)
    assert runner.tools_seen[-1] == []


# --- callbacks -----------------------------------------------------------------------------


async def test_approve_executes_once_edits_and_replies(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
    sessions: FakeSessionFactory,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    rec.replies.clear()

    assert await handler.handle(_press(data), rec.publish) is True

    assert gateway.executed == [(USER.user_id, ISSUE)]
    edit, result = rec.replies
    assert edit.edit_message_id == "m-preview"
    assert edit.text.startswith("Approved")
    assert edit.buttons is None
    assert result.edit_message_id is None
    assert result.reply_to == "m-preview"
    assert result.text  # rendered result
    (action,) = stores.pending.actions.values()
    assert action.status == "executed"
    assert action.call.arguments == {}
    assert stores.audit.actions() == ["tool.propose", "tool.approve", "tool.execute"]
    assert stores.audit.records[-1]["ok"] is True
    # transaction 1 committed before the write; transaction 2 is a separate one
    assert [s.committed for s in sessions.sessions[-2:]] == [True, True]


async def test_reject_never_executes(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    decoded = decode(data)
    assert decoded is not None
    rec.replies.clear()

    await handler.handle(_press(encode("reject", decoded[1])), rec.publish)

    assert gateway.executed == []
    (edit,) = rec.replies
    assert edit.text == ACTION_REJECTED_TEXT
    assert edit.edit_message_id == "m-preview"
    assert edit.buttons is None
    (action,) = stores.pending.actions.values()
    assert action.status == "rejected"
    assert action.call.arguments == {}
    assert stores.audit.actions() == ["tool.propose", "tool.reject"]


async def test_double_press_is_unavailable_and_executes_once(
    make_tool_handler, rec: Recorder, gateway: StubToolGateway, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    await handler.handle(_press(data), rec.publish)
    rec.replies.clear()
    await handler.handle(_press(data), rec.publish)
    (edit,) = rec.replies
    assert edit.text == ACTION_UNAVAILABLE_TEXT
    assert edit.buttons is None
    assert len(gateway.executed) == 1


async def test_approve_after_reject_does_nothing(
    make_tool_handler, rec: Recorder, gateway: StubToolGateway, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    decoded = decode(data)
    assert decoded is not None
    await handler.handle(_press(encode("reject", decoded[1])), rec.publish)
    await handler.handle(_press(data), rec.publish)
    assert rec.replies[-1].text == ACTION_UNAVAILABLE_TEXT
    assert gateway.executed == []


async def test_other_user_cannot_press(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    stores.identities.add_link("telegram", "2002", BOB)
    gateway.connected.add((BOB.user_id, "github"))
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    rec.replies.clear()
    await handler.handle(_press(data, ext="2002"), rec.publish)
    assert [r.text for r in rec.replies] == [ACTION_UNAVAILABLE_TEXT]
    assert gateway.executed == []
    (action,) = stores.pending.actions.values()
    assert action.status == "pending"  # a foreign press does not consume it


async def test_other_conversation_cannot_press(
    make_tool_handler, rec: Recorder, gateway: StubToolGateway, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    rec.replies.clear()
    await handler.handle(_press(data, chat="9999"), rec.publish)
    assert rec.replies[0].text == ACTION_UNAVAILABLE_TEXT
    assert gateway.executed == []


async def test_expired_action_is_unavailable(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    (action,) = stores.pending.actions.values()
    stores.pending.actions[action.id] = action.model_copy(
        update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    rec.replies.clear()
    await handler.handle(_press(data), rec.publish)
    assert rec.replies[0].text == ACTION_UNAVAILABLE_TEXT
    assert gateway.executed == []


@pytest.mark.parametrize(
    "data", ["", "x", "a:not-a-uuid", f"z:{uuid.uuid4()}", f"a:{uuid.uuid4()}"]
)
async def test_malformed_or_unknown_callback_is_unavailable(
    make_tool_handler, rec: Recorder, gateway: StubToolGateway, alice: LinkedUser, data: str
) -> None:
    await make_tool_handler().handle(_press(data or "-"), rec.publish)
    assert [r.text for r in rec.replies] == [ACTION_UNAVAILABLE_TEXT]
    assert gateway.executed == []


@pytest.mark.parametrize("status", [None, "pending", "disabled"])
async def test_presser_must_be_linked_and_active(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
    status: str | None,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    if status is None:
        await stores.identities.unlink("telegram", "1001")
    else:
        stores.identities.add_link(
            "telegram", "1001", LinkedUser(user_id=USER.user_id, email="a@x.test", status=status)
        )
    rec.replies.clear()
    await handler.handle(_press(data), rec.publish)
    assert [r.text for r in rec.replies] == [ACTION_UNAVAILABLE_TEXT]
    assert gateway.executed == []


async def test_callback_with_tools_disabled_is_unavailable(
    make_handler, rec: Recorder, stores: FakeStores, alice: LinkedUser
) -> None:
    action = await stores.pending.create(
        user_id=USER.user_id,
        channel="telegram",
        conversation_ref="1001",
        toolkit="github",
        call=ISSUE,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    await make_handler().handle(_press(encode("approve", action.id)), rec.publish)
    assert rec.replies[0].text == ACTION_UNAVAILABLE_TEXT
    assert stores.pending.actions[action.id].status == "pending"


async def test_duplicate_callback_delivery_executes_once(
    make_tool_handler, rec: Recorder, gateway: StubToolGateway, alice: LinkedUser
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    msg = _press(data, key="telegram:777")
    assert await handler.handle(msg, rec.publish) is True
    assert await handler.handle(msg, rec.publish) is False
    assert len(gateway.executed) == 1


async def test_failure_after_claim_never_reruns_the_write(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
    sessions: FakeSessionFactory,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)

    async def boom(_: OutboundReply) -> None:
        raise RuntimeError("queue down")

    msg = _press(data, key="telegram:888")
    with pytest.raises(RuntimeError):
        await handler.handle(msg, boom)
    assert len(gateway.executed) == 1
    assert sessions.sessions[-2].committed  # the claim was durable
    assert sessions.sessions[-1].rolled_back
    # the queue retries the same update: dedupe stops it, the write is not repeated
    assert await handler.handle(msg, rec.publish) is False
    assert len(gateway.executed) == 1


async def test_execute_failure_marks_failed(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    gateway.fail_next_execute = RuntimeError("secret detail")
    rec.replies.clear()
    await handler.handle(_press(data), rec.publish)
    edit, reply = rec.replies
    assert edit.text == ACTION_FAILED_TEXT
    assert "secret detail" not in reply.text
    (action,) = stores.pending.actions.values()
    assert action.status == "failed"
    assert stores.audit.records[-1]["action"] == "tool.execute"
    assert stores.audit.records[-1]["ok"] is False


async def test_approve_when_toolkit_disconnected_offers_connect(
    make_tool_handler,
    rec: Recorder,
    stores: FakeStores,
    gateway: StubToolGateway,
    alice: LinkedUser,
) -> None:
    handler = make_tool_handler()
    data = await _propose(handler, rec)
    gateway.connected.clear()
    rec.replies.clear()
    await handler.handle(_press(data), rec.publish)
    edit, reply = rec.replies
    assert edit.text == ACTION_FAILED_TEXT
    assert reply.buttons is not None
    assert reply.buttons[0][0].url == "https://connect.example.test/auth"
    assert gateway.executed == []


async def test_callbacks_are_rate_limited(
    make_tool_handler, rec: Recorder, gateway: StubToolGateway, alice: LinkedUser
) -> None:
    handler = make_tool_handler(rate_limit_per_minute=2)
    data = await _propose(handler, rec)  # 1st
    await handler.handle(_press("x"), rec.publish)  # 2nd
    rec.replies.clear()
    await handler.handle(_press(data), rec.publish)  # 3rd: limited
    assert rec.replies[0].edit_message_id is None
    assert gateway.executed == []


def test_proposal_preview_helper_matches_arguments() -> None:
    assert "Login page is broken" in render_proposal(ISSUE)
