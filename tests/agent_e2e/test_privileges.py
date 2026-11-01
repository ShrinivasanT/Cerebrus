"""What agent_service may not do (least privilege), checked against the live database."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .support import MARKS, Stack

pytestmark = MARKS

DENIED = [
    "SELECT * FROM control.link_codes",
    "SELECT id FROM control.link_codes",
    "SELECT * FROM brain.chunks",
    "SELECT count(*) FROM brain.documents",
    "SELECT password_hash FROM control.users",
    "SELECT * FROM control.users",
    "SELECT description FROM control.roles",
    "UPDATE control.users SET name = 'x'",
    "DELETE FROM control.user_roles",
    "INSERT INTO control.identities (user_id, provider, external_id) "
    "VALUES (gen_random_uuid(), 'telegram', 'x')",
    "INSERT INTO control.link_codes (user_id, channel, code_hash, expires_at) "
    "VALUES (gen_random_uuid(), 'telegram', repeat('a', 64), now())",
    "UPDATE control.users SET status = 'active'",
    "UPDATE control.identities SET external_id = 'x'",
    "UPDATE control.link_codes SET used_at = now()",
    "UPDATE agent.conversation_turns SET text = 'x'",
    "UPDATE agent.processed_messages SET dedupe_key = 'x'",
    "UPDATE agent.link_attempts SET channel = 'x'",
    "DELETE FROM control.identities",
    "DELETE FROM control.users",
]


@pytest.mark.parametrize("statement", DENIED)
async def test_agent_service_is_denied(stack: Stack, statement: str) -> None:
    with pytest.raises(DBAPIError) as caught:
        async with stack.agent_engine.begin() as conn:
            await conn.execute(text(statement))
    assert "permission denied" in str(caught.value).lower()


async def test_agent_service_can_use_its_own_tables(stack: Stack) -> None:
    key = f"e2e:priv:{uuid.uuid4().hex}"
    async with stack.agent_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agent.processed_messages (dedupe_key) VALUES (:k)"), {"k": key}
        )
        await conn.execute(
            text("DELETE FROM agent.processed_messages WHERE dedupe_key = :k"), {"k": key}
        )
        await conn.execute(text("SELECT id, email, status FROM control.users LIMIT 1"))
        await conn.execute(text("SELECT user_id FROM control.identities LIMIT 1"))
        # The user's own profile (0007): names and memberships only.
        await conn.execute(text("SELECT name FROM control.users LIMIT 1"))
        await conn.execute(
            text(
                "SELECT r.name FROM control.roles r "
                "JOIN control.user_roles ur ON ur.role_id = r.id LIMIT 1"
            )
        )
        await conn.execute(
            text(
                "SELECT d.name FROM control.departments d "
                "JOIN control.user_departments ud ON ud.department_id = d.id LIMIT 1"
            )
        )
