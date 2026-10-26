"""Tool policies end to end: rules in control.tool_policies decide who may use which toolkit.

Rules are inserted and removed as superuser (the Rig has no helper for them); the handler reads
them per message through ``control.user_toolkit_access`` as agent_service. Needs track S2's
handler wiring; without it these cases fail loudly rather than silently passing.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest_asyncio
from sqlalchemy import text

from agent.ports import ACTION_UNAVAILABLE_TEXT, TOOLS_NOT_ALLOWED_TEXT

from .support import MARKS, Rig

pytestmark = MARKS

ISSUE = "GITHUB_CREATE_AN_ISSUE"
WRITE = f'/tool {ISSUE} {{"owner": "acme", "repo": "demo", "title": "Policy marker title"}}'
READ = '/tool GITHUB_LIST_REPOSITORY_ISSUES {"owner": "acme", "repo": "demo"}'


class Policies:
    """Create and remove github rules; whatever is left is deleted at teardown."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.ids: list[uuid.UUID] = []

    async def _scalar(self, sql: str, **params: object) -> uuid.UUID:
        async with self.rig.stack.super_engine.begin() as conn:
            return (await conn.execute(text(sql), params)).scalar_one()

    async def add(
        self, *, access: str, role: str | None = None, department: str | None = None
    ) -> uuid.UUID:
        role_id = (
            await self._scalar("SELECT id FROM control.roles WHERE name = :n", n=role)
            if role
            else None
        )
        dept_id = (
            await self._scalar("SELECT id FROM control.departments WHERE name = :n", n=department)
            if department
            else None
        )
        rule_id = await self._scalar(
            "INSERT INTO control.tool_policies (toolkit, role_id, department_id, access) "
            "VALUES ('github', :r, :d, :a) RETURNING id",
            r=role_id,
            d=dept_id,
            a=access,
        )
        self.ids.append(rule_id)
        return rule_id

    async def remove(self, rule_id: uuid.UUID) -> None:
        async with self.rig.stack.super_engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM control.tool_policies WHERE id = :i"), {"i": rule_id}
            )
        self.ids.remove(rule_id)

    async def clear(self) -> None:
        for rule_id in list(self.ids):
            await self.remove(rule_id)


@pytest_asyncio.fixture(loop_scope="session")
async def policies(rig: Rig) -> AsyncIterator[Policies]:
    p = Policies(rig)
    try:
        yield p
    finally:
        await p.clear()


async def propose(rig: Rig, ext: str):  # type: ignore[no-untyped-def]
    replies = await rig.send(ext, WRITE)
    return rig.preview(replies)


async def test_no_rules_alice_gets_github(rig: Rig, policies: Policies) -> None:
    ext = await rig.link("alice")
    rig.gateway.connect_now(rig.user_id("alice"), "github")
    assert len(await rig.send(ext, READ)) == 1
    preview = await propose(rig, ext)
    assert preview.kind == "approval"


async def test_admin_only_write_rule_locks_a_member_out(rig: Rig, policies: Policies) -> None:
    await policies.add(access="write", role="admin")
    ext = await rig.link("alice")
    rig.gateway.connect_now(rig.user_id("alice"), "github")
    assert await rig.say(ext, WRITE) == TOOLS_NOT_ALLOWED_TEXT
    assert await rig.say(ext, READ) == TOOLS_NOT_ALLOWED_TEXT
    assert rig.executions() == 0


async def test_department_read_rule_allows_reads_and_refuses_writes(
    rig: Rig, policies: Policies
) -> None:
    await policies.add(access="read", department="Engineering")
    ext = await rig.link("alice")
    rig.gateway.connect_now(rig.user_id("alice"), "github")
    reads = await rig.send(ext, READ)
    assert len(reads) == 1 and reads[0].kind != "approval"
    assert await rig.say(ext, WRITE) == TOOLS_NOT_ALLOWED_TEXT
    assert rig.executions() == 0


async def test_approve_rechecks_write_access_at_press_time(rig: Rig, policies: Policies) -> None:
    ext = await rig.link("alice")
    user_id = rig.user_id("alice")
    rig.gateway.connect_now(user_id, "github")
    preview = await propose(rig, ext)  # no rules yet: allowed
    mid = rig.preview_id(preview)

    await policies.add(access="read", department="Engineering")  # rule changes afterwards
    replies = await rig.press(ext, mid, rig.button_data(preview, "Approve"))
    assert ACTION_UNAVAILABLE_TEXT in [r.text for r in replies]
    assert rig.executions() == 0

    # Deleting the rule does not resurrect the refused press: the action is not executed twice
    # or silently later. A fresh proposal works again.
    await policies.clear()
    fresh = await propose(rig, ext)
    replies = await rig.press(ext, rig.preview_id(fresh), rig.button_data(fresh, "Approve"))
    assert rig.executions(user_id, ISSUE) == 1, [r.text for r in replies]


async def test_deleting_the_rules_restores_access(rig: Rig, policies: Policies) -> None:
    rules = [
        await policies.add(access="write", role="admin"),
        await policies.add(access="read", department="Engineering"),
    ]
    ext = await rig.link("alice")
    rig.gateway.connect_now(rig.user_id("alice"), "github")
    assert await rig.say(ext, WRITE) == TOOLS_NOT_ALLOWED_TEXT

    for rule_id in rules:
        await policies.remove(rule_id)
    preview = await propose(rig, ext)
    assert preview.kind == "approval"
