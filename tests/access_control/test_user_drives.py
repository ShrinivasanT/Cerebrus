"""Phase 7: users' own Drives in the shared "User Drives" source.

* a file from alice's connected Drive shared only with alice never reaches bob's search;
* a file shared with both is stored once and found by both;
* after alice disconnects, a file only she could fetch is deleted (the shared one stays).

Like the rest of the suite this runs on a throwaway alias of the source type
(``google_drive_users_acltest_<run>``) with its own persona policies, over a private copy of the
demo manifest, and removes only what it created. Credentials are a fake: each persona connects
in fake mode and sees the demo files that name them directly.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
import pytest_asyncio
from sqlalchemy import text

from brain import jobs, user_drives
from brain.access import secure_search
from brain.db import make_engine, make_session_factory
from brain.embedding import FakeEmbedder
from brain.pipeline import PipelineContext, SourceInfo
from brain.storage import InMemoryStore
from brain.user_drives import DriveCredentials, UserDriveClients, current_fetcher
from cb_connectors import registry
from cb_connectors.google_drive import (
    FakeDriveClient,
    ManifestPermission,
    UserDrivesConnector,
)
from cb_policy import build_access_context

from .acl_support import (
    BROAD,
    DEMO_DIR,
    DEMO_MANIFEST,
    Q3,
    SUITE_MARKS,
    Env,
    _brain_settings,
    _Recorder,
)
from .acl_support import LINK_ONLY as PRIVATE

pytestmark = SUITE_MARKS


class FakeCredentials:
    """The control plane's credentials API: connected personas in fake mode, nothing else."""

    def __init__(self) -> None:
        self.connected: dict[uuid.UUID, str] = {}
        self.reports: list[tuple[uuid.UUID, bool]] = []

    async def get(self, user_id: uuid.UUID) -> DriveCredentials | None:
        email = self.connected.get(user_id)
        return None if email is None else DriveCredentials(mode="fake", email=email)

    async def report(self, user_id: uuid.UUID, *, ok: bool, error: str | None = None) -> None:
        self.reports.append((user_id, ok))


class UserDrivesWorld:
    def __init__(self, env: Env) -> None:
        self.env = env
        self.suffix = uuid.uuid4().hex[:8]
        self.alias = f"google_drive_users_acltest_{self.suffix}"
        self.work_dir = Path(tempfile.mkdtemp(prefix="acltest-ud-"))
        shutil.copytree(DEMO_DIR / "files", self.work_dir / "files")
        shutil.copy(DEMO_MANIFEST, self.work_dir / "manifest.json")
        self.drive = FakeDriveClient(self.work_dir / "manifest.json")
        # The link-only notes (no discoverable sharing) become alice's private file.
        self.drive.share(PRIVATE, ManifestPermission(type="user", email="alice@demo.test"))
        self.credentials = FakeCredentials()
        settings = _brain_settings(env.urls["TEST_BRAIN_DATABASE_URL"])
        self.engine = make_engine(settings)
        self.factory = make_session_factory(engine=self.engine)
        self.recorder = _Recorder()
        self.clients = UserDriveClients(self.credentials, lambda: self.drive)  # type: ignore[arg-type]
        alias = self.alias

        class AliasUserDrives(UserDrivesConnector):
            name: ClassVar[str] = alias

        registry.register(AliasUserDrives)

        def resolver(source: SourceInfo) -> UserDrivesConnector:
            user_id = current_fetcher.get()
            assert user_id is not None, "user drive jobs must run as a fetcher"
            return AliasUserDrives(source.config, self.clients.prepared(user_id))

        self.ctx = PipelineContext(
            session_factory=self.factory,
            engine=self.engine,
            resolve_connector=resolver,
            embedder=FakeEmbedder(),
            extractor=None,
            store=InMemoryStore(),
            publisher=self.recorder,
            settings=settings,
            user_drives=self.clients,
        )
        self.source_id: uuid.UUID | None = None

    async def start(self) -> None:
        async with self.factory() as session, session.begin():
            self.source_id = (
                await session.execute(
                    text(
                        "INSERT INTO brain.sources (type, name, config, enabled) "
                        "VALUES (:t, :n, CAST(:c AS jsonb), true) RETURNING id"
                    ),
                    {
                        "t": self.alias,
                        "n": f"acltest-ud-{self.suffix}",
                        "c": json.dumps({"default_level": "internal"}),
                    },
                )
            ).scalar_one()
        await self.env.create_policies(self.alias)

    @property
    def source(self) -> SourceInfo:
        assert self.source_id is not None
        return SourceInfo(
            id=self.source_id, type=self.alias, name="", config={"default_level": "internal"}
        )

    async def connect(self, persona: str) -> None:
        user_id = self.env.users[persona]
        self.credentials.connected[user_id] = f"{persona}@demo.test"
        await user_drives.backfill(self.ctx, user_id)
        await self.drain()

    async def disconnect(self, persona: str) -> None:
        user_id = self.env.users[persona]
        self.credentials.connected.pop(user_id, None)
        await user_drives.disconnect(self.ctx, user_id)
        await self.drain()

    async def drain(self) -> None:
        for _ in range(500):
            if not self.recorder.pending:
                return
            await jobs.handle_envelope(self.ctx, self.recorder.pending.pop(0))
        raise AssertionError("job loop did not settle")

    async def rows(self, external_id: str) -> list[tuple[uuid.UUID, str]]:
        async with self.factory() as session:
            result = await session.execute(
                text(
                    "SELECT id, status FROM brain.documents "
                    "WHERE source_id = :s AND external_id = :e"
                ),
                {"s": self.source_id, "e": external_id},
            )
            return [(r[0], r[1]) for r in result.all()]

    async def fetchers(self, external_id: str) -> set[uuid.UUID]:
        async with self.factory() as session:
            result = await session.execute(
                text(
                    "SELECT f.user_id FROM brain.document_fetchers f "
                    "JOIN brain.documents d ON d.id = f.document_id "
                    "WHERE d.source_id = :s AND d.external_id = :e"
                ),
                {"s": self.source_id, "e": external_id},
            )
            return {r[0] for r in result.all()}

    async def visible(self, persona: str) -> set[str]:
        async with self.env.search_factory() as session, session.begin():
            ctx = await build_access_context(session, self.env.user_id(persona))
            hits = await secure_search(
                session, self.env.query_embedder, ctx, BROAD, source_types=[self.alias], limit=20
            )
        return {h.external_id for h in hits}

    async def close(self) -> None:
        if self.source_id is not None:
            async with self.engine.begin() as conn:
                for user_id in self.env.users.values():
                    await conn.execute(
                        text("DELETE FROM brain.user_drive_cursors WHERE user_id = :u"),
                        {"u": user_id},
                    )
                for stmt in (
                    "DELETE FROM brain.chunks WHERE document_id IN "
                    "(SELECT id FROM brain.documents WHERE source_id = :s)",
                    "DELETE FROM brain.document_acl WHERE document_id IN "
                    "(SELECT id FROM brain.documents WHERE source_id = :s)",
                    "DELETE FROM brain.documents WHERE source_id = :s",  # fetchers cascade
                    "DELETE FROM brain.source_sync_state WHERE source_id = :s",
                    "DELETE FROM brain.sources WHERE id = :s",
                ):
                    await conn.execute(text(stmt), {"s": self.source_id})
        await self.env.delete_policies(self.alias)
        await self.engine.dispose()
        registry._classes.pop(self.alias, None)
        shutil.rmtree(self.work_dir, ignore_errors=True)


@pytest.fixture
def _point_at_world(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The handlers find "the" User Drives source by type; aim them at this world's alias."""
    holder: dict[str, Any] = {}

    async def source(_: PipelineContext) -> SourceInfo | None:
        return holder["world"].source

    monkeypatch.setattr(user_drives, "user_drives_source", source)
    monkeypatch.setattr(jobs, "_user_drives_source_id", [])
    yield holder


@pytest_asyncio.fixture(loop_scope="session")
async def ud_world(env: Env, _point_at_world: dict[str, Any]) -> AsyncIterator[UserDrivesWorld]:
    world = UserDrivesWorld(env)
    _point_at_world["world"] = world
    try:
        await world.start()
        await world.connect("alice")
        await world.connect("bob")
        yield world
    finally:
        await world.close()


async def test_a_file_only_alice_has_never_reaches_bob(ud_world: UserDrivesWorld) -> None:
    assert [s for _, s in await ud_world.rows(PRIVATE)] == ["indexed"]
    assert await ud_world.fetchers(PRIVATE) == {ud_world.env.users["alice"]}
    assert PRIVATE in await ud_world.visible("alice")
    for persona in ("bob", "cfo", "eve", "anonymous"):
        assert PRIVATE not in await ud_world.visible(persona), persona


async def test_a_file_shared_with_both_is_stored_once_and_found_by_both(
    ud_world: UserDrivesWorld,
) -> None:
    rows = await ud_world.rows(Q3)
    assert len(rows) == 1 and rows[0][1] == "indexed"
    users = ud_world.env.users
    assert await ud_world.fetchers(Q3) == {users["alice"], users["bob"]}
    assert Q3 in await ud_world.visible("alice")
    assert Q3 in await ud_world.visible("bob")


async def test_disconnect_deletes_what_only_that_user_could_fetch(
    ud_world: UserDrivesWorld,
) -> None:
    await ud_world.disconnect("alice")
    assert [s for _, s in await ud_world.rows(PRIVATE)] == ["deleted"]
    assert PRIVATE not in await ud_world.visible("alice")
    # Bob still fetches the shared file, so it stays (its Drive sharing still lets alice find it).
    assert [s for _, s in await ud_world.rows(Q3)] == ["indexed"]
    assert await ud_world.fetchers(Q3) == {ud_world.env.users["bob"]}
    assert Q3 in await ud_world.visible("bob")
