"""control.redeem_link_code as agent_service, and /link through the handler."""

from __future__ import annotations

from datetime import timedelta

from agent.ports import (
    LINK_COOLDOWN_TEXT,
    LINK_INVALID_TEXT,
    LINK_OK_PREFIX,
    NOT_LINKED_TEXT,
    RedeemResult,
)
from cb_common.linking import generate_link_code

from .support import MARKS, Rig

pytestmark = MARKS


async def test_valid_code_links_once_and_cannot_be_reused(rig: Rig) -> None:
    ext, other = rig.new_ext(), rig.new_ext()
    code = await rig.make_code(rig.user_id("alice"))
    assert await rig.redeem(ext, code) == (RedeemResult.OK, rig.user_id("alice"))
    assert await rig.identity_users(ext) == [rig.user_id("alice")]
    assert (await rig.redeem(other, code))[0] == RedeemResult.INVALID
    assert await rig.identity_users(other) == []


async def test_expired_code_is_invalid(rig: Rig) -> None:
    ext = rig.new_ext()
    code = await rig.make_code(rig.user_id("alice"), expires_in=-timedelta(minutes=1))
    assert (await rig.redeem(ext, code))[0] == RedeemResult.INVALID
    assert await rig.identity_users(ext) == []


async def test_code_for_another_channel_is_invalid(rig: Rig) -> None:
    ext = rig.new_ext()
    code = await rig.make_code(rig.user_id("alice"), channel="slack")
    assert (await rig.redeem(ext, code))[0] == RedeemResult.INVALID
    assert await rig.identity_users(ext) == []


async def test_unknown_code_is_invalid(rig: Rig) -> None:
    assert (await rig.redeem(rig.new_ext(), generate_link_code()))[0] == RedeemResult.INVALID


async def test_chat_account_linked_to_another_user_is_refused(rig: Rig) -> None:
    ext = rig.new_ext()
    first = await rig.make_code(rig.user_id("alice"))
    second = await rig.make_code(rig.user_id("bob"))
    assert (await rig.redeem(ext, first))[0] == RedeemResult.OK
    assert (await rig.redeem(ext, second))[0] == RedeemResult.ALREADY_LINKED
    assert await rig.identity_users(ext) == [rig.user_id("alice")]


async def test_relinking_the_same_user_is_ok_and_consumes_the_code(rig: Rig) -> None:
    ext = rig.new_ext()
    first = await rig.make_code(rig.user_id("alice"))
    second = await rig.make_code(rig.user_id("alice"))
    assert (await rig.redeem(ext, first))[0] == RedeemResult.OK
    assert await rig.redeem(ext, second) == (RedeemResult.OK, rig.user_id("alice"))
    assert await rig.identity_users(ext) == [rig.user_id("alice")]
    assert (await rig.redeem(rig.new_ext(), second))[0] == RedeemResult.INVALID


async def test_disabled_user_cannot_link(rig: Rig) -> None:
    ext = rig.new_ext()
    code = await rig.make_code(rig.user_id("pat"))
    assert (await rig.redeem(ext, code))[0] == RedeemResult.DISABLED
    assert await rig.identity_users(ext) == []


async def test_link_command_success_whoami_and_unlink(rig: Rig) -> None:
    ext = rig.new_ext()
    code = await rig.make_code(rig.user_id("alice"))
    reply = await rig.say(ext, f"/link {code}")
    assert reply == f"{LINK_OK_PREFIX}alice@demo.test"
    assert "alice@demo.test" in await rig.say(ext, "/whoami")
    await rig.say(ext, "/unlink")
    assert await rig.say(ext, "/whoami") == NOT_LINKED_TEXT
    assert await rig.identity_users(ext) == []


async def test_link_command_failures_all_give_the_same_text(rig: Rig) -> None:
    ext = rig.new_ext()
    expired = await rig.make_code(rig.user_id("alice"), expires_in=-timedelta(minutes=1))
    disabled = await rig.make_code(rig.user_id("pat"))
    for attempt in ("not a code", generate_link_code(), expired, disabled):
        assert await rig.say(ext, f"/link {attempt}") == LINK_INVALID_TEXT
    assert await rig.identity_users(ext) == []


async def test_cooldown_after_repeated_failures_blocks_even_a_valid_code(rig: Rig) -> None:
    ext = rig.new_ext()
    for _ in range(5):
        assert await rig.say(ext, f"/link {generate_link_code()}") == LINK_INVALID_TEXT
    await rig.say(ext, f"/link {generate_link_code()}")  # the 6th may already trip the cooldown
    valid = await rig.make_code(rig.user_id("alice"))
    assert await rig.say(ext, f"/link {valid}") == LINK_COOLDOWN_TEXT
    assert await rig.identity_users(ext) == []
    # Other chat accounts are unaffected.
    assert "alice@demo.test" in await rig.say(await rig.link("alice"), "/whoami")
