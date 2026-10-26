"""Shared machinery for the agent end-to-end suite.

The world (an isolated indexed copy of the demo corpus), personas and the alias source type come
from ``tests/access_control/acl_support.py``, loaded by path so this suite does not depend on how
pytest sets ``sys.path``. Nothing here calls an LLM, Telegram or Google.

The agent modules (``agent.handler`` etc.) are imported lazily so that collecting this package
works before they exist and without the TEST_* variables.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import os
import random
import sys
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from agent.ports import RedeemResult
from cb_common.chat import InboundChatMessage, OutboundReply
from cb_common.linking import generate_link_code, hash_link_code

CHANNEL = "telegram"
REQUIRED_URLS = (
    "TEST_AGENT_DATABASE_URL",
    "TEST_BRAIN_SEARCH_DATABASE_URL",
    "TEST_BRAIN_DATABASE_URL",
    "TEST_DATABASE_URL",
    "TEST_SUPERUSER_DATABASE_URL",
    "TEST_BRAIN_API_TOKEN",
)
MARKS = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]


def _load_acl() -> ModuleType:
    name = "agent_e2e_acl_support"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[1] / "access_control" / "acl_support.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


acl = _load_acl()
SENTINEL: str = acl.SENTINEL
ROBOT: str = acl.ROBOT
SALARY: str = acl.SALARY
PRESS: str = acl.PRESS
TARGETED: dict[str, str] = acl.TARGETED
BROAD: str = acl.BROAD

Publish = Callable[[OutboundReply], Awaitable[None]]


def require_env() -> dict[str, str]:
    values = {n: os.environ.get(n, "") for n in REQUIRED_URLS}
    missing = [n for n, v in values.items() if not v]
    if missing:
        pytest.skip(f"{', '.join(missing)} not set")
    return values


def external_hash(channel: str, external_id: str) -> str:
    return hashlib.sha256(f"{channel}:{external_id}".encode()).hexdigest()


def fresh_external_id() -> str:
    return str(random.SystemRandom().randrange(10**9, 10**10))


@dataclass
class Stack:
    """Session-scoped wiring: engines, world, in-process brain-api and its client."""

    env: Any
    world: Any
    urls: dict[str, str]
    super_engine: AsyncEngine
    control_engine: AsyncEngine
    agent_engine: AsyncEngine
    agent_factory: async_sessionmaker[AsyncSession]
    http: httpx.AsyncClient
    titles: dict[str, str] = field(default_factory=dict)

    def brain(self) -> Any:
        from agent.brain_client import HttpBrainClient

        return HttpBrainClient(
            "http://brain-api",
            self.urls["TEST_BRAIN_API_TOKEN"],
            http=self.http,
            source_types=[self.world.alias],
        )

    async def close(self) -> None:
        await self.http.aclose()
        await self.agent_engine.dispose()
        await self.control_engine.dispose()
        await self.super_engine.dispose()
        await self.world.close()
        await self.env.close()


async def build_stack() -> Stack:
    from brain.embedding import FakeEmbedder
    from cb_common.db import create_engine, create_session_factory

    urls = require_env()
    env = await acl.make_env()
    world = await acl.build_world(env)
    try:
        settings_cls = importlib.import_module("brain_api.settings").BrainApiSettings
        app = importlib.import_module("brain_api.main").create_app(
            settings_cls(
                app_env="test",
                database_url=urls["TEST_BRAIN_SEARCH_DATABASE_URL"],
                rabbitmq_url="amqp://unused:unused@127.0.0.1:1/",
                brain_api_token=urls["TEST_BRAIN_API_TOKEN"],
                embeddings_backend="fake",
                embedding_dim=world.embedder.dim,
            ),
            embedder=FakeEmbedder(world.embedder.dim),
            session_factory=env.search_factory,
        )
        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://brain-api"
        )
        agent_engine = create_engine(urls["TEST_AGENT_DATABASE_URL"])
        stack = Stack(
            env=env,
            world=world,
            urls=urls,
            super_engine=create_engine(urls["TEST_SUPERUSER_DATABASE_URL"]),
            control_engine=create_engine(urls["TEST_DATABASE_URL"]),
            agent_engine=agent_engine,
            agent_factory=create_session_factory(agent_engine),
            http=http,
        )
    except BaseException:
        await world.close()
        await env.close()
        raise
    # Document titles as the agent shows them in "Sources" (title, else external id).
    for persona in ("alice", "cfo"):
        for hit in await world.search(persona, BROAD):
            stack.titles.setdefault(hit.external_id, hit.title or hit.external_id)
    return stack


class Rig:
    """Per-test handler plus a ledger of everything the test created, removed at the end."""

    def __init__(self, stack: Stack) -> None:
        from agent.answer import FakeAnswerer
        from agent.handler import HandlerConfig, MessageHandler
        from agent.planner import FakePlanner
        from agent.tools.catalog import ALL_TOOLKITS
        from agent.tools.fake import FakeToolGateway

        self.stack = stack
        self.tag = uuid.uuid4().hex[:10]
        self.published: list[OutboundReply] = []
        # Users start connected to nothing; tests call ``gateway.connect_now`` or /connect.
        self.gateway = FakeToolGateway(ALL_TOOLKITS)
        self.handler = MessageHandler(
            session_factory=stack.agent_factory,
            brain=stack.brain(),
            answerer=FakeAnswerer(),
            config=HandlerConfig(rate_limit_per_minute=1000, toolkits=tuple(ALL_TOOLKITS)),
            tool_gateway=self.gateway,
            planner=FakePlanner(),
        )
        self._ext: set[str] = set()
        self._hashes: set[str] = set()
        self._users: list[uuid.UUID] = []
        self._pending_ids: set[uuid.UUID] = set()
        self._counter = 0

    async def publish(self, reply: OutboundReply) -> None:
        self.published.append(reply)

    # --- ids and rows ---------------------------------------------------------------------------

    def new_ext(self) -> str:
        ext = fresh_external_id()
        self._ext.add(ext)
        return ext

    def title(self, external_id: str) -> str:
        return self.stack.titles[external_id]

    def user_id(self, persona: str) -> uuid.UUID:
        return self.stack.env.users[persona]

    async def make_user(self, status: str) -> uuid.UUID:
        async with self.stack.super_engine.begin() as conn:
            user_id = (
                await conn.execute(
                    text(
                        "INSERT INTO control.users (email, name, status, auth_provider) "
                        "VALUES (:e, 'agent e2e', :s, 'password') RETURNING id"
                    ),
                    {"e": f"agente2e-{self.tag}-{status}@demo.test", "s": status},
                )
            ).scalar_one()
        self._users.append(user_id)
        return user_id

    async def make_code(
        self,
        user_id: uuid.UUID,
        *,
        channel: str = CHANNEL,
        expires_in: timedelta = timedelta(minutes=10),
    ) -> str:
        """Insert a link code as control_plane (the role that owns the table's writes)."""
        code = generate_link_code()
        code_hash = hash_link_code(code)
        assert code_hash is not None
        async with self.stack.control_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO control.link_codes (user_id, channel, code_hash, expires_at) "
                    "VALUES (:u, :c, :h, :x)"
                ),
                {"u": user_id, "c": channel, "h": code_hash, "x": datetime.now(UTC) + expires_in},
            )
        self._hashes.add(code_hash)
        return code

    async def redeem(
        self, ext: str, code: str, *, channel: str = CHANNEL
    ) -> tuple[RedeemResult, uuid.UUID | None]:
        """control.redeem_link_code as agent_service."""
        self._ext.add(ext)
        code_hash = hash_link_code(code)
        assert code_hash is not None
        async with self.stack.agent_factory() as session, session.begin():
            row = (
                await session.execute(
                    text("SELECT result, linked_user_id FROM control.redeem_link_code(:h, :c, :e)"),
                    {"h": code_hash, "c": channel, "e": ext},
                )
            ).one()
        return RedeemResult(row[0]), row[1]

    async def identity_users(self, ext: str) -> list[uuid.UUID]:
        async with self.stack.agent_factory() as session:
            rows = await session.execute(
                text("SELECT user_id FROM control.identities WHERE external_id = :e"), {"e": ext}
            )
            return [r[0] for r in rows.all()]

    async def turn_count(self, ext: str) -> int:
        async with self.stack.super_engine.begin() as conn:
            return (
                await conn.execute(
                    text("SELECT count(*) FROM agent.conversation_turns WHERE conversation_ref=:e"),
                    {"e": ext},
                )
            ).scalar_one()

    # --- talking to the agent -------------------------------------------------------------------

    def message(self, ext: str, body: str, *, dedupe_key: str | None = None) -> InboundChatMessage:
        self._ext.add(ext)
        self._counter += 1
        return InboundChatMessage(
            channel=CHANNEL,
            external_user_id=ext,
            conversation_ref=ext,
            message_id=str(self._counter),
            text=body,
            received_at=datetime.now(UTC),
            dedupe_key=dedupe_key or f"e2e:{self.tag}:{uuid.uuid4().hex}",
        )

    async def say(self, ext: str, body: str, *, sentinel_ok: bool = False) -> str:
        """One message in, exactly one reply out; returns its text."""
        before = len(self.published)
        msg = self.message(ext, body)
        assert await self.handler.handle(msg, self.publish) is True
        replies = self.published[before:]
        assert len(replies) == 1
        assert replies[0].reply_to == msg.message_id
        assert replies[0].conversation_ref == ext
        if not sentinel_ok:
            assert SENTINEL not in replies[0].text
        return replies[0].text

    async def send(
        self, ext: str, body: str, *, dedupe_key: str | None = None
    ) -> list[OutboundReply]:
        """One message in; every reply it produced (possibly several, or none)."""
        before = len(self.published)
        assert await self.handler.handle(
            self.message(ext, body, dedupe_key=dedupe_key), self.publish
        )
        return self.published[before:]

    async def press(
        self,
        ext: str,
        message_id: str,
        data: str,
        *,
        conversation_ref: str | None = None,
        dedupe_key: str | None = None,
    ) -> list[OutboundReply]:
        """A button press on ``message_id`` (the preview). ``conversation_ref`` defaults to the
        presser's own chat (a private chat has the same id as its user)."""
        self._ext.add(ext)
        ref = conversation_ref or ext
        self._ext.add(ref)
        before = len(self.published)
        msg = InboundChatMessage(
            channel=CHANNEL,
            external_user_id=ext,
            conversation_ref=ref,
            message_id=message_id,
            kind="callback",
            text="",
            callback_data=data,
            received_at=datetime.now(UTC),
            dedupe_key=dedupe_key or f"e2e:{self.tag}:{uuid.uuid4().hex}",
        )
        await self.handler.handle(msg, self.publish)
        return self.published[before:]

    async def link(self, persona: str) -> str:
        """A fresh chat id linked to ``persona``'s user through /link."""
        from agent.ports import LINK_OK_PREFIX

        ext = self.new_ext()
        code = await self.make_code(self.user_id(persona))
        reply = await self.say(ext, f"/link {code}")
        assert reply.startswith(LINK_OK_PREFIX), reply
        return ext

    # --- tools ----------------------------------------------------------------------------------

    def preview(self, replies: list[OutboundReply]) -> OutboundReply:
        """The single approval preview among ``replies``; remembers its action id for cleanup."""
        previews = [r for r in replies if r.kind == "approval"]
        assert len(previews) == 1, [r.kind for r in replies]
        assert previews[0].buttons is not None
        self._pending_ids.add(self.action_id(previews[0]))
        return previews[0]

    @staticmethod
    def preview_id(preview: OutboundReply) -> str:
        """There is no Telegram here, so the preview's message id is synthetic. The agent edits
        whatever ``message_id`` the callback carries."""
        return f"{preview.reply_to}-preview"

    @staticmethod
    def button_data(preview: OutboundReply, label: str) -> str:
        assert preview.buttons is not None
        found = [b.callback_data for row in preview.buttons for b in row if b.text == label]
        assert len(found) == 1 and found[0] is not None
        return found[0]

    def action_id(self, preview: OutboundReply) -> uuid.UUID:
        from agent.approvals import decode

        decoded = decode(self.button_data(preview, "Approve"))
        assert decoded is not None
        return decoded[1]

    def executions(self, user_id: uuid.UUID | None = None, slug: str | None = None) -> int:
        """Writes the fake gateway has run (optionally of one user / slug)."""

        def field_of(entry: Any, name: str) -> Any:
            return entry[name] if isinstance(entry, dict) else getattr(entry, name)

        return sum(
            1
            for e in self.gateway.executed
            if (user_id is None or str(field_of(e, "user_id")) == str(user_id))
            and (slug is None or field_of(e, "slug") == slug)
        )

    async def audit(self, target_id: str) -> list[tuple[str, dict[str, Any]]]:
        """(action, metadata) of the audit rows for a pending action id or toolkit, oldest first."""
        async with self.stack.super_engine.begin() as conn:
            rows = await conn.execute(
                text(
                    "SELECT action, metadata FROM control.audit_log "
                    "WHERE target_id = :t AND action LIKE 'tool.%' ORDER BY created_at, id"
                ),
                {"t": target_id},
            )
            return [(r[0], r[1]) for r in rows.all()]

    async def pending_row(self, action_id: uuid.UUID) -> Any:
        """(status, arguments) of one pending action, read as superuser; None if absent."""
        async with self.stack.super_engine.begin() as conn:
            return (
                await conn.execute(
                    text("SELECT status, arguments FROM agent.pending_actions WHERE id = :i"),
                    {"i": action_id},
                )
            ).first()

    async def expire(self, action_id: uuid.UUID) -> None:
        async with self.stack.super_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE agent.pending_actions SET expires_at = now() - interval '1 minute' "
                    "WHERE id = :i"
                ),
                {"i": action_id},
            )

    # --- cleanup (superuser) --------------------------------------------------------------------

    async def cleanup(self) -> None:
        async with self.stack.super_engine.begin() as conn:
            for ext in self._ext:
                await conn.execute(
                    text("DELETE FROM control.identities WHERE external_id = :e"), {"e": ext}
                )
                await conn.execute(
                    text("DELETE FROM agent.conversation_turns WHERE conversation_ref = :e"),
                    {"e": ext},
                )
                await conn.execute(
                    text("DELETE FROM agent.pending_actions WHERE conversation_ref = :e"),
                    {"e": ext},
                )
                for channel in (CHANNEL, "slack"):
                    await conn.execute(
                        text("DELETE FROM agent.link_attempts WHERE external_hash = :h"),
                        {"h": external_hash(channel, ext)},
                    )
            await conn.execute(
                text("DELETE FROM agent.processed_messages WHERE dedupe_key LIKE :p"),
                {"p": f"e2e:{self.tag}:%"},
            )
            for code_hash in self._hashes:
                await conn.execute(
                    text("DELETE FROM control.link_codes WHERE code_hash = :h"), {"h": code_hash}
                )
            for action_id in self._pending_ids:
                await conn.execute(
                    text("DELETE FROM agent.pending_actions WHERE id = :i"), {"i": action_id}
                )
                await conn.execute(
                    text("DELETE FROM control.audit_log WHERE target_id = :t"),
                    {"t": str(action_id)},
                )
            for user_id in self._users:
                await conn.execute(
                    text("DELETE FROM agent.pending_actions WHERE user_id = :u"), {"u": user_id}
                )
                await conn.execute(
                    text("DELETE FROM agent.tool_sessions WHERE user_id = :u"), {"u": user_id}
                )
                await conn.execute(text("DELETE FROM control.users WHERE id = :u"), {"u": user_id})
