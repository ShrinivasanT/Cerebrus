"""Access changes take effect without re-embedding (the FakeEmbedder input count never grows).

Each test builds its own world: it mutates Drive state, group membership or source config, which
would break the shared matrix world.
"""

from __future__ import annotations

from .acl_support import DEMO_CONFIG, ONBOARD, PRESS, Q3, ROBOT, SUITE_MARKS, VISIBLE, World

pytestmark = SUITE_MARKS


async def test_unsharing_robot_arm_from_eng_removes_it_for_alice_and_bob(
    live_world: World,
) -> None:
    w = live_world
    assert ROBOT in await w.visible("alice") and ROBOT in await w.visible("bob")
    inputs = w.embedder.inputs

    w.client.unshare(ROBOT, w.group("eng"), "group")
    await w.poll()

    assert ROBOT not in await w.visible("alice")
    assert ROBOT not in await w.visible("bob")
    # Only the permission changed: nothing else moved, nothing was embedded.
    assert await w.visible("alice") == VISIBLE["alice"] - {ROBOT}
    assert await w.visible("bob") == VISIBLE["bob"] - {ROBOT}
    assert await w.visible("cfo") == VISIBLE["cfo"]
    assert w.embedder.inputs == inputs


async def test_removing_bob_from_robotics_removes_robot_arm_after_group_sync(
    live_world: World,
) -> None:
    w = live_world
    assert ROBOT in await w.visible("bob")
    inputs = w.embedder.inputs

    def drop_bob(manifest: dict) -> None:  # type: ignore[type-arg]
        for group in manifest["groups"]:
            if group["email"] == w.group("robotics"):
                # Keep the group non-empty: group sync only rewrites groups it still sees.
                group["members"] = [{"type": "user", "email": "carol@demo.test"}]

    w.swap_manifest(drop_bob)
    await w.sync_groups()

    bob = await w.visible("bob")
    assert ROBOT not in bob
    # Bob keeps what his own user ACL entry and the domain grant give him (q3 names him).
    assert bob == {Q3, ONBOARD, PRESS}
    assert await w.visible("alice") == VISIBLE["alice"]  # alice is a direct eng member
    assert w.embedder.inputs == inputs


async def test_a_folder_rule_making_engineering_confidential_removes_it_for_alice(
    live_world: World,
) -> None:
    w = live_world
    assert ROBOT in await w.visible("alice")
    inputs = w.embedder.inputs

    config = {
        **DEMO_CONFIG,
        "folder_rules": [
            *DEMO_CONFIG["folder_rules"],
            {"folder_id": "fld_engineering", "level": "confidential"},
        ],
    }
    await w.set_config(config)
    await w.reclassify()

    assert await w.level(ROBOT) == "confidential"
    alice = await w.visible("alice")
    assert ROBOT not in alice and Q3 not in alice
    assert alice == {ONBOARD, PRESS}
    assert ROBOT not in await w.visible("bob")
    assert w.embedder.inputs == inputs
