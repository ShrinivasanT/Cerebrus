"""Conversation memory never crosses users, and duplicate deliveries are ignored."""

from __future__ import annotations

from agent.ports import UNLINKED_TEXT

from .support import MARKS, PRESS, ROBOT, TARGETED, Rig

pytestmark = MARKS


async def test_history_does_not_survive_unlink(rig: Rig) -> None:
    ext = await rig.link("alice")
    first = await rig.say(ext, TARGETED[ROBOT])
    assert rig.title(ROBOT) in first
    assert await rig.turn_count(ext) == 2

    assert await rig.say(ext, "/unlink") == UNLINKED_TEXT
    assert await rig.turn_count(ext) == 0

    follow_up = await rig.say(ext, "and what about the torque and the gripper?")
    assert rig.title(ROBOT) not in follow_up
    assert first.split("\n\nSources:")[0] not in follow_up


async def test_anonymous_turns_are_not_reused_after_linking(rig: Rig) -> None:
    ext = rig.new_ext()
    assert rig.title(PRESS) in await rig.say(ext, TARGETED[PRESS])
    code = await rig.make_code(rig.user_id("alice"))
    await rig.say(ext, f"/link {code}")
    assert await rig.turn_count(ext) == 0


async def test_duplicate_dedupe_key_is_ignored(rig: Rig) -> None:
    ext = rig.new_ext()
    msg = rig.message(ext, TARGETED[PRESS], dedupe_key=f"e2e:{rig.tag}:dup")
    assert await rig.handler.handle(msg, rig.publish) is True
    published = len(rig.published)
    turns = await rig.turn_count(ext)
    assert published == 1
    assert await rig.handler.handle(msg, rig.publish) is False
    assert len(rig.published) == published
    assert await rig.turn_count(ext) == turns
