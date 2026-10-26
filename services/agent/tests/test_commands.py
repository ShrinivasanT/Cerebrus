from __future__ import annotations

import uuid

import pytest

from agent.commands import HELP_TEXT, RESET_TEXT, parse_command
from agent.ports import (
    LINK_ALREADY_TEXT,
    LINK_COOLDOWN_TEXT,
    LINK_INVALID_TEXT,
    LINK_OK_PREFIX,
    NOT_LINKED_TEXT,
    UNLINKED_TEXT,
    HistoryTurn,
    LinkedUser,
)
from agent.testing import USER, FakeRunner, FakeStores, Recorder, make_msg
from cb_common.linking import generate_link_code, hash_link_code


def test_parse_command() -> None:
    assert parse_command("hello") is None
    assert parse_command("/") is None
    cmd = parse_command("/Link@CerebrusBot  ABCDE-FGHJK ")
    assert cmd is not None
    assert (cmd.name, cmd.args) == ("link", "ABCDE-FGHJK")
    cmd = parse_command("/help@bot")
    assert cmd is not None
    assert cmd.name == "help"


@pytest.mark.parametrize("text", ["/start", "/help", "/help@mybot"])
async def test_help(make_handler, rec: Recorder, text: str) -> None:
    await make_handler().handle(make_msg(text), rec.publish)
    assert rec.replies[0].text == HELP_TEXT
    assert rec.replies[0].kind == "system"


def _code_for(stores: FakeStores, user: LinkedUser = USER) -> str:
    code = generate_link_code()
    h = hash_link_code(code)
    assert h is not None
    stores.identities.add_code(h, user)
    return code


async def test_link_ok_clears_memory(make_handler, rec: Recorder, stores: FakeStores) -> None:
    await stores.memory.append("telegram", "1001", None, [HistoryTurn(role="user", text="x")])
    code = _code_for(stores)
    await make_handler().handle(make_msg(f"/link {code}"), rec.publish)
    assert rec.replies[0].text == f"{LINK_OK_PREFIX}alice@demo.test"
    assert stores.memory.turns == []
    assert await stores.identities.resolve("telegram", "1001") == USER


async def test_link_invalid_code_records_failure(
    make_handler, rec: Recorder, stores: FakeStores
) -> None:
    await make_handler().handle(make_msg(f"/link {generate_link_code()}"), rec.publish)
    assert rec.replies[0].text == LINK_INVALID_TEXT
    assert len(stores.identities.failures) == 1


@pytest.mark.parametrize("arg", ["", "garbage", "12345"])
async def test_link_malformed(make_handler, rec: Recorder, stores: FakeStores, arg: str) -> None:
    await make_handler().handle(make_msg(f"/link {arg}"), rec.publish)
    assert rec.replies[0].text == LINK_INVALID_TEXT
    assert stores.identities.redeem_calls == 0
    assert len(stores.identities.failures) == 1


async def test_link_disabled_user_looks_invalid(
    make_handler, rec: Recorder, stores: FakeStores
) -> None:
    disabled = LinkedUser(user_id=uuid.uuid4(), email="d@x.test", status="disabled")
    code = _code_for(stores, disabled)
    await make_handler().handle(make_msg(f"/link {code}"), rec.publish)
    assert rec.replies[0].text == LINK_INVALID_TEXT
    assert len(stores.identities.failures) == 1
    assert await stores.identities.resolve("telegram", "1001") is None


async def test_link_already_linked(make_handler, rec: Recorder, stores: FakeStores) -> None:
    other = LinkedUser(user_id=uuid.uuid4(), email="o@x.test", status="active")
    stores.identities.add_link("telegram", "1001", other)
    code = _code_for(stores)
    await make_handler().handle(make_msg(f"/link {code}"), rec.publish)
    assert rec.replies[0].text == LINK_ALREADY_TEXT
    assert stores.identities.failures == []


async def test_link_cooldown_after_five_failures(
    make_handler, rec: Recorder, stores: FakeStores
) -> None:
    handler = make_handler()
    for _ in range(5):
        await handler.handle(make_msg(f"/link {generate_link_code()}"), rec.publish)
    assert {r.text for r in rec.replies} == {LINK_INVALID_TEXT}
    # Even a valid code is refused while cooling down.
    code = _code_for(stores)
    await handler.handle(make_msg(f"/link {code}"), rec.publish)
    assert rec.replies[-1].text == LINK_COOLDOWN_TEXT
    assert await stores.identities.resolve("telegram", "1001") is None


async def test_link_cooldown_is_per_account(
    make_handler, rec: Recorder, stores: FakeStores
) -> None:
    handler = make_handler()
    for _ in range(5):
        await handler.handle(make_msg(f"/link {generate_link_code()}", ext="1"), rec.publish)
    code = _code_for(stores)
    await handler.handle(make_msg(f"/link {code}", ext="2", chat="2"), rec.publish)
    assert rec.replies[-1].text.startswith(LINK_OK_PREFIX)


async def test_link_with_bot_suffix(make_handler, rec: Recorder, stores: FakeStores) -> None:
    code = _code_for(stores)
    await make_handler().handle(make_msg(f"/link@cerebrus_bot {code}"), rec.publish)
    assert rec.replies[0].text.startswith(LINK_OK_PREFIX)


async def test_unlink(make_handler, rec: Recorder, stores: FakeStores) -> None:
    stores.identities.add_link("telegram", "1001", USER)
    await stores.memory.append(
        "telegram", "1001", USER.user_id, [HistoryTurn(role="user", text="x")]
    )
    handler = make_handler()
    await handler.handle(make_msg("/unlink"), rec.publish)
    assert rec.replies[0].text == UNLINKED_TEXT
    assert stores.memory.turns == []
    await handler.handle(make_msg("/unlink"), rec.publish)
    assert rec.replies[1].text == NOT_LINKED_TEXT


async def test_whoami(make_handler, rec: Recorder, stores: FakeStores) -> None:
    handler = make_handler()
    await handler.handle(make_msg("/whoami"), rec.publish)
    assert rec.replies[0].text == NOT_LINKED_TEXT
    stores.identities.add_link("telegram", "1001", USER)
    await handler.handle(make_msg("/whoami"), rec.publish)
    assert "alice@demo.test" in rec.replies[1].text
    assert "active" in rec.replies[1].text


async def test_reset(make_handler, rec: Recorder, stores: FakeStores, runner: FakeRunner) -> None:
    handler = make_handler()
    await handler.handle(make_msg("q1"), rec.publish)
    assert stores.memory.turns
    await handler.handle(make_msg("/reset"), rec.publish)
    assert rec.replies[-1].text == RESET_TEXT
    await handler.handle(make_msg("q2"), rec.publish)
    assert runner.calls[-1][2] == []


async def test_commands_never_reach_the_graph(
    make_handler, rec: Recorder, runner: FakeRunner
) -> None:
    for text in ["/start", "/whoami", "/reset", "/unlink", "/link"]:
        await make_handler().handle(make_msg(text), rec.publish)
    assert runner.calls == []


async def test_start_with_a_code_links_like_link(
    make_handler, rec: Recorder, stores: FakeStores
) -> None:
    """A t.me/<bot>?start=CODE deep link arrives as "/start CODE"."""
    code = _code_for(stores)
    await make_handler().handle(make_msg(f"/start {code}"), rec.publish)
    assert rec.replies[0].text == f"{LINK_OK_PREFIX}alice@demo.test"
    assert await stores.identities.resolve("telegram", "1001") == USER
