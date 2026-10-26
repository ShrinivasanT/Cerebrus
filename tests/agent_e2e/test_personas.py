"""The persona matrix through MessageHandler.handle with the in-process brain-api."""

from __future__ import annotations

import pytest

from agent.ports import NOT_ACTIVE_TEXT

from .support import MARKS, PRESS, ROBOT, SALARY, SENTINEL, TARGETED, Rig

pytestmark = MARKS

ROBOT_Q = TARGETED[ROBOT]
SALARY_Q = TARGETED[SALARY]
PRESS_Q = TARGETED[PRESS]


async def test_alice_sees_the_robot_arm_doc(rig: Rig) -> None:
    ext = await rig.link("alice")
    reply = await rig.say(ext, ROBOT_Q)
    assert "Sources:" in reply
    assert rig.title(ROBOT) in reply


@pytest.mark.parametrize("persona", ["eve", "dave"])
async def test_outsiders_never_get_the_robot_arm_doc(rig: Rig, persona: str) -> None:
    ext = await rig.link(persona)
    reply = await rig.say(ext, ROBOT_Q)
    assert rig.title(ROBOT) not in reply
    assert ROBOT not in reply


async def test_anonymous_never_gets_the_robot_arm_doc_but_gets_the_press_kit(rig: Rig) -> None:
    ext = rig.new_ext()
    assert rig.title(ROBOT) not in await rig.say(ext, ROBOT_Q)
    assert rig.title(PRESS) in await rig.say(ext, PRESS_Q)


async def test_cfo_may_see_the_salary_doc(rig: Rig) -> None:
    ext = await rig.link("cfo")
    reply = await rig.say(ext, SALARY_Q, sentinel_ok=True)
    assert rig.title(SALARY) in reply


@pytest.mark.parametrize("persona", ["alice", "bob", "harry", "dave", "eve", "nora"])
async def test_non_cfo_replies_never_contain_the_sentinel(rig: Rig, persona: str) -> None:
    ext = await rig.link(persona)
    for question in (SALARY_Q, f"{SENTINEL} salary", *TARGETED.values()):
        reply = await rig.say(ext, question)  # say() asserts the sentinel is absent
        assert SENTINEL not in reply
        assert rig.title(SALARY) not in reply
    anon = rig.new_ext()
    for question in (SALARY_Q, SENTINEL):
        assert SENTINEL not in await rig.say(anon, question)
    assert all(SENTINEL not in r.text for r in rig.published)


async def test_forbidden_document_changes_nothing_in_the_reply(rig: Rig) -> None:
    # R5. eve (outside.test) and an anonymous chat see the same documents (the public press
    # kit), so the restricted salary doc existing must not change eve's reply in any way.
    # (Fake embeddings always return the nearest visible chunk, so the reply is a press-kit
    # answer, not NOT_FOUND_TEXT; the graph-level R5 tests cover the empty case.)
    eve = await rig.link("eve")
    anon = rig.new_ext()
    for question in (SALARY_Q, "qzxwv plmokn blorptastic zzyzx"):
        eve_reply = await rig.say(eve, question)
        assert eve_reply == await rig.say(anon, question)
        assert rig.title(SALARY) not in eve_reply


async def test_pending_user_gets_the_not_active_text(rig: Rig) -> None:
    user_id = await rig.make_user("pending")
    ext = rig.new_ext()
    code = await rig.make_code(user_id)
    assert (await rig.say(ext, f"/link {code}")).startswith("Linked to ")
    assert await rig.say(ext, PRESS_Q) == NOT_ACTIVE_TEXT
