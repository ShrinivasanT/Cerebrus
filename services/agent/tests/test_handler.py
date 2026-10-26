from __future__ import annotations

import uuid

import pytest

from agent.handler import HandlerConfig
from agent.ports import (
    NOT_ACTIVE_TEXT,
    RATE_LIMITED_TEXT,
    LinkedUser,
)
from agent.testing import USER, FakeRunner, FakeSessionFactory, FakeStores, Recorder, make_msg


async def test_duplicate_dedupe_key_returns_false_and_publishes_nothing(
    make_handler, rec: Recorder, runner: FakeRunner
) -> None:
    handler = make_handler()
    msg = make_msg("hello", key="telegram:1")
    assert await handler.handle(msg, rec.publish) is True
    assert await handler.handle(msg, rec.publish) is False
    assert len(rec.replies) == 1
    assert len(runner.calls) == 1


async def test_reply_targets_message_and_conversation(make_handler, rec: Recorder) -> None:
    handler = make_handler()
    await handler.handle(make_msg("hi", message_id="77", chat="555"), rec.publish)
    reply = rec.replies[0]
    assert reply.reply_to == "77"
    assert reply.conversation_ref == "555"
    assert reply.channel == "telegram"
    assert reply.kind == "answer"


async def test_rate_limit(make_handler, rec: Recorder, runner: FakeRunner) -> None:
    handler = make_handler(HandlerConfig(rate_limit_per_minute=2))
    for _ in range(3):
        await handler.handle(make_msg("q"), rec.publish)
    assert [r.text for r in rec.replies][-1] == RATE_LIMITED_TEXT
    assert rec.replies[-1].kind == "system"
    assert len(runner.calls) == 2


async def test_rate_limit_is_per_external_user(make_handler, rec: Recorder) -> None:
    handler = make_handler(HandlerConfig(rate_limit_per_minute=1))
    await handler.handle(make_msg("q", ext="1"), rec.publish)
    await handler.handle(make_msg("q", ext="2"), rec.publish)
    assert all(r.text != RATE_LIMITED_TEXT for r in rec.replies)


async def test_publish_failure_propagates_and_rolls_back(
    make_handler, sessions: FakeSessionFactory
) -> None:
    handler = make_handler()

    async def boom(_: object) -> None:
        raise RuntimeError("queue down")

    with pytest.raises(RuntimeError):
        await handler.handle(make_msg("hi"), boom)  # type: ignore[arg-type]
    assert sessions.sessions[0].rolled_back
    assert not sessions.sessions[0].committed


async def test_success_commits(make_handler, rec: Recorder, sessions: FakeSessionFactory) -> None:
    await make_handler().handle(make_msg("hi"), rec.publish)
    assert sessions.sessions[0].committed


async def test_anonymous_runs_with_none_user(
    make_handler, rec: Recorder, runner: FakeRunner
) -> None:
    await make_handler().handle(make_msg("what is x"), rec.publish)
    assert runner.calls[0][0] is None
    assert runner.calls[0][1] == "what is x"


async def test_linked_active_user_passes_user_id(
    make_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores
) -> None:
    stores.identities.add_link("telegram", "1001", USER)
    await make_handler().handle(make_msg("q"), rec.publish)
    assert runner.calls[0][0] == USER.user_id


@pytest.mark.parametrize("status", ["pending", "disabled"])
async def test_inactive_user_gets_not_active_and_no_search(
    make_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores, status: str
) -> None:
    stores.identities.add_link(
        "telegram", "1001", LinkedUser(user_id=uuid.uuid4(), email="p@x.test", status=status)
    )
    await make_handler().handle(make_msg("q"), rec.publish)
    assert rec.replies[0].text == NOT_ACTIVE_TEXT
    assert runner.calls == []
    assert stores.memory.turns == []


async def test_only_answered_outcomes_are_stored(
    make_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores
) -> None:
    handler = make_handler()
    runner.outcome = "not_found"
    await handler.handle(make_msg("a"), rec.publish)
    runner.outcome = "unavailable"
    await handler.handle(make_msg("b"), rec.publish)
    assert stores.memory.turns == []

    runner.outcome = "answered"
    await handler.handle(make_msg("c"), rec.publish)
    roles = [t.role for *_, t in stores.memory.turns]
    assert roles == ["user", "assistant"]
    assistant = stores.memory.turns[1][3]
    assert assistant.cited_chunk_ids == runner.cited
    assert stores.memory.turns[0][3].cited_chunk_ids == []


async def test_history_is_passed_back(make_handler, rec: Recorder, runner: FakeRunner) -> None:
    handler = make_handler()
    await handler.handle(make_msg("first"), rec.publish)
    await handler.handle(make_msg("second"), rec.publish)
    history = runner.calls[1][2]
    assert [t.role for t in history] == ["user", "assistant"]
    assert history[0].text == "first"


async def test_memory_keyed_by_user_anonymous_never_sees_linked_turns(
    make_handler, rec: Recorder, runner: FakeRunner, stores: FakeStores
) -> None:
    handler = make_handler()
    stores.identities.add_link("telegram", "1001", USER)
    await handler.handle(make_msg("secret question"), rec.publish)
    await stores.identities.unlink("telegram", "1001")  # e.g. unlinked via the web app
    await handler.handle(make_msg("follow up"), rec.publish)
    assert runner.calls[1][0] is None
    assert runner.calls[1][2] == []


async def test_non_command_slash_text_with_path_is_still_a_command_only_if_known_shape(
    make_handler, rec: Recorder, runner: FakeRunner
) -> None:
    # "/etc/passwd please" is not a known command: it gets help, never reaches the graph.
    await make_handler().handle(make_msg("/etc/passwd please"), rec.publish)
    assert runner.calls == []
    assert "Commands" in rec.replies[0].text
