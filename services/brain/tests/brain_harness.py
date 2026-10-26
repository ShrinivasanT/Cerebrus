"""Shared helpers for the brain integration tests (imported via conftest's sys.path tweak).

The harness wires the real pipeline to a real Postgres (as ``brain_worker``) with fake
everything else: a ``FakeConnector`` or a ``GoogleDriveConnector`` over ``FakeDriveClient``, the
``FakeEmbedder``, an in-memory object store and a publisher that records instead of publishing.
Each harness owns one ``brain.sources`` row and removes everything it created on ``close``.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from brain import jobs
from brain.db import make_engine, make_session_factory
from brain.embedding import FakeEmbedder
from brain.pipeline import ConnectorResolver, PipelineContext, Publisher, SourceInfo
from brain.runtime import ConnectorFactory
from brain.settings import BrainSettings
from brain.storage import InMemoryStore
from cb_common.models import Source
from cb_common.queue import MessageEnvelope
from cb_connectors import AclEntry, AclResult, DocumentRef, FetchedContent
from cb_connectors.fake import FakeConnector

REPO_ROOT = Path(__file__).resolve().parents[3]
DEMO_MANIFEST = REPO_ROOT / "infra" / "demo" / "drive" / "manifest.json"
DEMO_CONFIG: dict[str, Any] = {
    "default_level": "internal",
    "folder_rules": [
        {"folder_id": "fld_hr", "level": "confidential"},
        {"folder_id": "fld_payroll", "level": "restricted"},
        {"folder_id": "fld_public", "level": "public"},
    ],
}


def env_urls() -> tuple[str, str] | None:
    db, mq = os.environ.get("TEST_BRAIN_DATABASE_URL"), os.environ.get("TEST_RABBITMQ_URL")
    return (db, mq) if db and mq else None


def make_settings(**overrides: Any) -> BrainSettings:
    urls = env_urls()
    assert urls is not None
    values: dict[str, Any] = {
        "database_url": urls[0],
        "rabbitmq_url": urls[1],
        "minio_root_user": "test",
        "minio_root_password": "test",
        "embeddings_backend": "fake",
        "google_drive_mode": "fake",
        "demo_drive_manifest": DEMO_MANIFEST,
        "demo_drive_state": None,
        "entity_extraction_enabled": False,
    }
    values.update(overrides)
    return BrainSettings(**values)


class RecordingSpans:
    """A SpanRecorder that keeps ``(name, attrs, error)`` per finished span."""

    def __init__(self) -> None:
        self.spans: list[tuple[str, dict[str, Any], str | None]] = []

    @asynccontextmanager
    async def span(
        self, name: str, *, user_id: uuid.UUID | None = None, **attrs: Any
    ) -> AsyncIterator[Any]:
        data = dict(attrs)
        error: list[str] = []

        class Handle:
            def set(self, **more: Any) -> None:
                data.update(more)

            def fail(self, code: str) -> None:
                error.append(code)

        try:
            yield Handle()
        except Exception as exc:
            error.append(type(exc).__name__)
            raise
        finally:
            self.spans.append((name, data, error[0] if error else None))

    def named(self, name: str) -> list[dict[str, Any]]:
        return [a for n, a, _ in self.spans if n == name]


class RecordingPublisher(Publisher):
    """Records every envelope; ``pending`` is what ``Harness.drain`` has not processed yet."""

    def __init__(self) -> None:
        self.history: list[MessageEnvelope] = []
        self.pending: list[MessageEnvelope] = []

    async def publish(self, envelope: MessageEnvelope) -> None:
        self.history.append(envelope)
        self.pending.append(envelope)

    def of_type(
        self, job_type: str, *, source_id: uuid.UUID | None = None
    ) -> list[MessageEnvelope]:
        return [
            e
            for e in self.history
            if e.type == job_type
            and (source_id is None or e.payload.get("source_id") == str(source_id))
        ]

    def external_ids(self, job_type: str) -> list[str]:
        return [str(e.payload["external_id"]) for e in self.of_type(job_type)]

    def clear(self) -> None:
        self.history.clear()
        self.pending.clear()


def make_ref(
    external_id: str,
    *,
    title: str | None = None,
    version: str = "1",
    parents: tuple[str, ...] = (),
    mime_type: str = "text/plain",
    is_folder: bool = False,
    trashed: bool = False,
    size_bytes: int | None = None,
) -> DocumentRef:
    return DocumentRef(
        source="fake",
        external_id=external_id,
        title=title or external_id,
        mime_type=mime_type,
        version=version,
        parents=parents,
        is_folder=is_folder,
        trashed=trashed,
        size_bytes=size_bytes,
    )


def text_content(body: str, mime_type: str = "text/plain") -> FetchedContent:
    return FetchedContent(data=body.encode(), mime_type=mime_type)


def acl_of(*entries: tuple[str, str | None], partial: bool = False) -> AclResult:
    return AclResult(
        entries=[AclEntry(principal_type=t, principal_id=p) for t, p in entries],  # type: ignore[arg-type]
        partial=partial,
    )


@dataclass
class Harness:
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    settings: BrainSettings
    source_id: uuid.UUID
    recorder: RecordingPublisher
    embedder: FakeEmbedder
    store: InMemoryStore
    ctx: PipelineContext
    connector: Any  # FakeConnector, or whatever the resolver returns
    extra_group_ids: list[str] = field(default_factory=list)
    extra_entity_names: list[str] = field(default_factory=list)

    # --- driving the pipeline ------------------------------------------------------------------

    async def drain(self, max_jobs: int = 1000) -> int:
        """Process recorded jobs through the real dispatcher until none are left."""
        processed = 0
        while self.recorder.pending:
            envelope = self.recorder.pending.pop(0)
            await jobs.handle_envelope(self.ctx, envelope)
            processed += 1
            assert processed <= max_jobs, "job loop did not settle"
        return processed

    # --- reading the database ------------------------------------------------------------------

    async def row(self, external_id: str) -> dict[str, Any] | None:
        async with self.session_factory() as session:
            result = await session.execute(
                text(
                    "SELECT id, title, status, skip_reason, last_error, classification_level, "
                    "version, content_hash, minio_key, acl_partial, acl_synced_at, indexed_at, "
                    "deleted_at, parents FROM brain.documents "
                    "WHERE source_id = :s AND external_id = :e"
                ),
                {"s": self.source_id, "e": external_id},
            )
            found = result.mappings().first()
            return dict(found) if found else None

    async def chunks(self, external_id: str) -> list[tuple[uuid.UUID, int, str]]:
        async with self.session_factory() as session:
            result = await session.execute(
                text(
                    "SELECT c.id, c.ordinal, c.text FROM brain.chunks c "
                    "JOIN brain.documents d ON d.id = c.document_id "
                    "WHERE d.source_id = :s AND d.external_id = :e ORDER BY c.ordinal"
                ),
                {"s": self.source_id, "e": external_id},
            )
            return [(r[0], r[1], r[2]) for r in result.all()]

    async def acl(self, external_id: str) -> set[tuple[str, str | None]]:
        async with self.session_factory() as session:
            result = await session.execute(
                text(
                    "SELECT a.principal_type, a.principal_id FROM brain.document_acl a "
                    "JOIN brain.documents d ON d.id = a.document_id "
                    "WHERE d.source_id = :s AND d.external_id = :e"
                ),
                {"s": self.source_id, "e": external_id},
            )
            return {(r[0], r[1]) for r in result.all()}

    async def statuses(self) -> dict[str, str]:
        async with self.session_factory() as session:
            result = await session.execute(
                text("SELECT external_id, status FROM brain.documents WHERE source_id = :s"),
                {"s": self.source_id},
            )
            return {r[0]: r[1] for r in result.all()}

    async def sync_state(self) -> dict[str, Any] | None:
        async with self.session_factory() as session:
            result = await session.execute(
                text("SELECT * FROM brain.source_sync_state WHERE source_id = :s"),
                {"s": self.source_id},
            )
            found = result.mappings().first()
            return dict(found) if found else None

    async def set_config(self, config: dict[str, Any]) -> None:
        async with self.session_factory() as session, session.begin():
            await session.execute(
                text("UPDATE brain.sources SET config = CAST(:c AS jsonb) WHERE id = :s"),
                {"c": _json(config), "s": self.source_id},
            )

    async def set_enabled(self, enabled: bool) -> None:
        async with self.session_factory() as session, session.begin():
            await session.execute(
                text("UPDATE brain.sources SET enabled = :e WHERE id = :s"),
                {"e": enabled, "s": self.source_id},
            )

    def source_info(self) -> SourceInfo:
        return SourceInfo(id=self.source_id, type="fake", name="", config={})

    # --- cleanup -------------------------------------------------------------------------------

    async def close(self) -> None:
        await purge_source(
            self.engine, self.source_id, self.extra_group_ids, self.extra_entity_names
        )
        await self.engine.dispose()


def _json(value: Any) -> str:
    return json.dumps(value)


async def purge_source(
    engine: AsyncEngine,
    source_id: uuid.UUID,
    group_ids: list[str] | None = None,
    entity_names: list[str] | None = None,
) -> None:
    """Delete everything one test created. Never touches other sources' rows."""
    statements = [
        "DELETE FROM brain.chunks WHERE document_id IN "
        "(SELECT id FROM brain.documents WHERE source_id = :s)",
        "DELETE FROM brain.document_acl WHERE document_id IN "
        "(SELECT id FROM brain.documents WHERE source_id = :s)",
        "DELETE FROM brain.documents WHERE source_id = :s",
        "DELETE FROM brain.drive_folders WHERE source_id = :s",
        "DELETE FROM brain.drive_watch_channels WHERE source_id = :s",
        "DELETE FROM brain.source_sync_state WHERE source_id = :s",
        "DELETE FROM brain.sources WHERE id = :s",
    ]
    async with engine.begin() as conn:
        for stmt in statements:
            await conn.execute(text(stmt), {"s": source_id})
        for name in entity_names or []:
            await conn.execute(text("DELETE FROM brain.entities WHERE name = :n"), {"n": name})
        for group in group_ids or []:
            await conn.execute(
                text("DELETE FROM brain.principal_groups WHERE group_id = :g"), {"g": group}
            )


async def create_source(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    type_: str,
    config: dict[str, Any] | None = None,
    enabled: bool = True,
) -> uuid.UUID:
    async with session_factory() as session, session.begin():
        source = Source(
            type=type_,
            name=f"it-{type_}-{uuid.uuid4().hex[:12]}",
            config=config or {},
            enabled=enabled,
        )
        session.add(source)
        await session.flush()
        return source.id


async def build_harness(
    *,
    type_: str = "fake",
    config: dict[str, Any] | None = None,
    connector: Any | None = None,
    resolver: ConnectorResolver | None = None,
    settings: BrainSettings | None = None,
    extractor: Any | None = None,
) -> Harness:
    """A harness over a fresh source. Pass ``resolver`` for real connector types."""
    settings = settings or make_settings()
    engine = make_engine(settings)
    session_factory = make_session_factory(engine)
    source_id = await create_source(session_factory, type_=type_, config=config)
    if connector is None and resolver is None:
        connector = FakeConnector(config or {})
    if resolver is None:
        fixed = connector

        def resolver(_: SourceInfo) -> Any:
            return fixed

    embedder = FakeEmbedder()
    store = InMemoryStore()
    recorder = RecordingPublisher()
    ctx = PipelineContext(
        session_factory=session_factory,
        engine=engine,
        resolve_connector=resolver,
        embedder=embedder,
        extractor=extractor,
        store=store,
        publisher=recorder,
        settings=settings,
    )
    return Harness(
        engine, session_factory, settings, source_id, recorder, embedder, store, ctx, connector
    )


async def build_drive_harness(**settings_overrides: Any) -> Harness:
    """A harness over the demo corpus: GoogleDriveConnector + FakeDriveClient."""
    settings = make_settings(**settings_overrides)
    factory = ConnectorFactory(settings)
    harness = await build_harness(
        type_="google_drive", config=DEMO_CONFIG, resolver=factory, settings=settings
    )
    harness.connector = factory.drive_client()  # the FakeDriveClient, for edit/share/trash
    return harness
