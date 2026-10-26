"""Ingestion job handlers (plan §5.3).

Every handler is idempotent and safe to run twice: jobs are delivered at-least-once. Per-document
work happens in one transaction that starts with a per-document advisory lock, so two jobs for the
same document serialize and the second sees the first one's result (and usually does nothing).

Rules that matter here:

* R2 - when unsure, narrow: the connector already returns the narrower ACL; this module stores it
  as given and flags ``acl_partial``.
* Nothing in this module logs document or chunk text, only ids, counts and error *types*.
* Old chunks stay in place until the new ones are written in the same transaction, so a failed
  re-index never leaves a document without content.
* Writes to MinIO and the queue that must not happen for rolled-back work run *after* commit.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from brain.chunking import chunk_document
from brain.classification import resolve_level
from brain.db import lock_document, source_lock
from brain.embedding import Embedder
from brain.extraction import Extractor, store_extractions
from brain.parsing import ParseError, UnsupportedType, parse
from brain.settings import BrainSettings
from brain.storage import ObjectStore, document_prefix, object_key
from cb_common.jobs import (
    DocumentDeleteJob,
    DocumentUpsertJob,
    JobType,
    SourceJob,
    job_envelope,
)
from cb_common.logging import get_logger
from cb_common.models import (
    Chunk,
    Document,
    DocumentAcl,
    DriveFolder,
    PrincipalGroup,
    Source,
    SourceSyncState,
)
from cb_common.queue import MessageEnvelope
from cb_common.spans import NullSpanRecorder, SpanHandle, SpanRecorder
from cb_connectors import AclResult, Connector, DocumentRef, SkipDocument
from cb_connectors.google_drive import DriveNotFoundError

log = get_logger(__name__)

MAX_REASON_CHARS = 200
GROUP_INSERT_BATCH = 1000


class Publisher:
    """Publishes job envelopes to the ingestion queue (tests substitute a recorder)."""

    async def publish(self, envelope: MessageEnvelope) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class SourceInfo:
    """The parts of a ``brain.sources`` row the pipeline needs."""

    id: uuid.UUID
    type: str
    name: str
    config: Mapping[str, Any]

    @property
    def default_level(self) -> str:
        return str(self.config.get("default_level") or "internal")

    @property
    def folder_rules(self) -> dict[str, str]:
        rules: dict[str, str] = {}
        for rule in self.config.get("folder_rules") or []:
            if isinstance(rule, Mapping) and rule.get("folder_id") and rule.get("level"):
                rules[str(rule["folder_id"])] = str(rule["level"])
        return rules


ConnectorResolver = Callable[[SourceInfo], Connector]


@dataclass
class PipelineContext:
    """Everything a handler needs; tests pass fakes for the connector, embedder and store."""

    session_factory: async_sessionmaker[AsyncSession]
    engine: AsyncEngine
    resolve_connector: ConnectorResolver
    embedder: Embedder
    extractor: Extractor | None
    store: ObjectStore
    publisher: Publisher
    settings: BrainSettings
    # Extra knobs tests may override.
    parse_timeout_seconds: float | None = field(default=None)
    # Trace spans (``ingest.document``); nothing is recorded by default.
    spans: SpanRecorder = field(default_factory=NullSpanRecorder)
    # The effective Drive mode (dashboard value, else env); defaults to the env setting.
    drive_mode: Callable[[], str] | None = field(default=None)
    # Phase 7: per-user Drive clients (``brain.user_drives.UserDriveClients``); None in tests and
    # processes that never touch the "User Drives" source.
    user_drives: Any = field(default=None)

    @property
    def effective_drive_mode(self) -> str:
        return self.drive_mode() if self.drive_mode is not None else self.settings.google_drive_mode

    @property
    def parse_timeout(self) -> float:
        return self.parse_timeout_seconds or self.settings.parse_timeout_seconds


class _After:
    """Side effects to run once the transaction has committed."""

    def __init__(self) -> None:
        self._actions: list[Callable[[], Awaitable[None]]] = []

    def add(self, action: Callable[[], Awaitable[None]]) -> None:
        self._actions.append(action)

    async def run(self) -> None:
        for action in self._actions:
            await action()


# --- small helpers ------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


async def _publish(ctx: PipelineContext, job_type: JobType, payload: Any) -> None:
    await ctx.publisher.publish(job_envelope(job_type, payload))


async def load_source(
    ctx: PipelineContext, source_id: uuid.UUID, *, job: str, require_enabled: bool = True
) -> SourceInfo | None:
    """Load the source, or None (logged) if it is missing or disabled: both are no-ops."""
    async with ctx.session_factory() as session:
        row = await session.get(Source, source_id)
    if row is None:
        log.warning("source_not_found", source_id=str(source_id), job=job)
        return None
    if require_enabled and not row.enabled:
        log.info("source_disabled_skipped", source_id=str(source_id), job=job)
        return None
    return SourceInfo(id=row.id, type=row.type, name=row.name, config=dict(row.config or {}))


async def _set_state(session: AsyncSession, source_id: uuid.UUID, **values: Any) -> None:
    """Upsert fields of the source's sync state row."""
    stmt = pg_insert(SourceSyncState).values(source_id=source_id, **values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[SourceSyncState.source_id], set_={**values, "updated_at": _now()}
    )
    await session.execute(stmt)


async def _refresh_counters(session: AsyncSession, source_id: uuid.UUID) -> None:
    rows = await session.execute(
        select(Document.status, func.count())
        .where(Document.source_id == source_id, Document.status.in_(("indexed", "failed")))
        .group_by(Document.status)
    )
    counts = {status: n for status, n in rows.all()}
    await _set_state(
        session,
        source_id,
        documents_indexed=counts.get("indexed", 0),
        documents_failed=counts.get("failed", 0),
    )


async def _folder_parents(session: AsyncSession, source_id: uuid.UUID) -> dict[str, list[str]]:
    rows = await session.execute(
        select(DriveFolder.folder_id, DriveFolder.parents).where(DriveFolder.source_id == source_id)
    )
    return {folder_id: list(parents or []) for folder_id, parents in rows.all()}


async def _persist_folders(
    session: AsyncSession, source_id: uuid.UUID, folders: Sequence[DocumentRef]
) -> None:
    """Upsert the folder ancestry cache (used for classification rules)."""
    for ref in folders:
        stmt = pg_insert(DriveFolder).values(
            source_id=source_id,
            folder_id=ref.external_id,
            name=ref.title,
            parents=list(ref.parents),
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[DriveFolder.source_id, DriveFolder.folder_id],
                set_={
                    "name": stmt.excluded.name,
                    "parents": stmt.excluded.parents,
                    "updated_at": _now(),
                },
            )
        )


async def _replace_acl(session: AsyncSession, document_id: uuid.UUID, acl: AclResult) -> None:
    """Replace the document's ACL rows (atomically, as part of the caller's transaction)."""
    await session.execute(delete(DocumentAcl).where(DocumentAcl.document_id == document_id))
    seen: set[tuple[str, str | None]] = set()
    rows: list[dict[str, Any]] = []
    for entry in acl.entries:
        key = (entry.principal_type, entry.principal_id)
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "document_id": document_id,
                "principal_type": entry.principal_type,
                "principal_id": entry.principal_id,
                "role": entry.role,
            }
        )
    if rows:
        await session.execute(pg_insert(DocumentAcl), rows)


def _error_type(exc: BaseException) -> str:
    return type(exc).__name__


# --- document handlers --------------------------------------------------------------------------


async def upsert_document(
    ctx: PipelineContext,
    source_id: uuid.UUID,
    external_id: str,
    ref: Mapping[str, Any] | None = None,
) -> None:
    """Bring one document in line with the source (plan §5.3 ``upsert_document``)."""
    source = await load_source(ctx, source_id, job="document.upsert")
    if source is None:
        return
    async with ctx.spans.span("ingest.document", source_id=str(source_id)) as sp:
        await _upsert_traced(ctx, source, external_id, ref, sp)


async def _upsert_traced(
    ctx: PipelineContext,
    source: SourceInfo,
    external_id: str,
    ref: Mapping[str, Any] | None,
    sp: SpanHandle,
) -> None:
    connector = ctx.resolve_connector(source)

    doc_ref: DocumentRef | None = None
    if ref is not None:
        doc_ref = DocumentRef.model_validate(dict(ref))
        if doc_ref.external_id != external_id:
            doc_ref = None  # a mismatched snapshot is ignored; ask the source instead
    if doc_ref is None:
        doc_ref = await connector.get_document(external_id)
    if doc_ref is None:
        # Gone or no longer visible to us: same as a delete.
        sp.set(outcome="deleted")
        await delete_document(ctx, source.id, external_id)
        return

    after = _After()
    async with ctx.session_factory() as session, session.begin():
        await lock_document(session, source.id, external_id)
        await _upsert_locked(ctx, session, source, connector, doc_ref, after, sp)
    await after.run()


async def _upsert_locked(
    ctx: PipelineContext,
    session: AsyncSession,
    source: SourceInfo,
    connector: Connector,
    ref: DocumentRef,
    after: _After,
    sp: SpanHandle,
) -> None:
    settings = ctx.settings
    now = _now()

    # 1. Folders only feed the ancestry cache; they are not documents.
    if ref.is_folder:
        sp.set(outcome="folder")
        await _upsert_folder(ctx, session, source, ref, after)
        return
    # 2. Trashed means deleted.
    if ref.trashed:
        sp.set(outcome="deleted")
        await _delete_locked(ctx, session, source.id, ref.external_id, after)
        return

    doc = (
        await session.execute(
            select(Document).where(
                Document.source_id == source.id, Document.external_id == ref.external_id
            )
        )
    ).scalar_one_or_none()

    # 3. ACL is synced every time: cheap, and it never triggers an embedding.
    try:
        acl = await connector.sync_acl(ref)
    except DriveNotFoundError:
        sp.set(outcome="deleted")
        await _delete_locked(ctx, session, source.id, ref.external_id, after)
        return

    # 4. Classification level from the nearest folder rule.
    level = resolve_level(
        ref.parents,
        await _folder_parents(session, source.id),
        source.folder_rules,
        source.default_level,
    )

    if doc is None:
        doc = Document(
            source_id=source.id,
            external_id=ref.external_id,
            classification_level=level,
            status="pending",
        )
        session.add(doc)
    previous_status = doc.status
    previous_key = doc.minio_key
    doc.title = ref.title
    doc.url = ref.url
    doc.mime_type = ref.mime_type
    doc.parents = list(ref.parents)
    doc.size_bytes = ref.size_bytes
    doc.source_updated_at = ref.modified_at
    doc.classification_level = level
    doc.acl_partial = acl.partial
    doc.acl_synced_at = now
    doc.updated_at = now
    await session.flush()
    await _replace_acl(session, doc.id, acl)

    # 5. Same version and already indexed: metadata, ACL and level are all that can have changed.
    if (
        previous_status == "indexed"
        and ref.version is not None
        and doc.version == ref.version
        and doc.deleted_at is None
    ):
        log.info("document_unchanged", source_id=str(source.id), external_id=ref.external_id)
        sp.set(outcome="unchanged")
        await _refresh_counters(session, source.id)
        return

    # 6. Fetch (size limits first, so big files are never downloaded).
    if ref.size_bytes is not None and ref.size_bytes > settings.max_file_bytes:
        sp.set(outcome="skipped")
        await _mark_skipped(ctx, session, source, doc, ref, "file too large", after)
        return
    try:
        content = await connector.fetch(ref)
    except SkipDocument as exc:
        sp.set(outcome="skipped")
        await _mark_skipped(ctx, session, source, doc, ref, str(exc), after)
        return
    if len(content.data) > settings.max_file_bytes:
        sp.set(outcome="skipped", mime_type=content.mime_type)
        await _mark_skipped(ctx, session, source, doc, ref, "file too large", after)
        return

    # 7. Same bytes as before (and chunks still there): nothing to re-embed.
    sha = hashlib.sha256(content.data).hexdigest()
    if doc.content_hash == sha and await session.scalar(
        select(exists().where(Chunk.document_id == doc.id))
    ):
        doc.version = ref.version
        _mark_indexed(doc, now)
        sp.set(outcome="unchanged", mime_type=content.mime_type)
        await _refresh_counters(session, source.id)
        log.info(
            "document_content_unchanged", source_id=str(source.id), external_id=ref.external_id
        )
        return

    # 8. Store the original, parse (in a thread, with a timeout), chunk and embed.
    key = object_key(source.id, ref.external_id, sha)
    await ctx.store.put(key, content.data, content.mime_type)
    discard_new_object = _discard(ctx, key, keep=previous_key)
    try:
        parsed = await asyncio.wait_for(
            asyncio.to_thread(parse, content.data, content.mime_type), ctx.parse_timeout
        )
    except UnsupportedType as exc:
        sp.set(outcome="skipped", mime_type=content.mime_type)
        await _mark_skipped(ctx, session, source, doc, ref, str(exc), after)
        return
    except (ParseError, TimeoutError) as exc:
        # Poison file: record the error type and ack; retrying would not help.
        error = "ParseTimeout" if isinstance(exc, TimeoutError) else str(exc) or _error_type(exc)
        doc.version = ref.version
        doc.status = "failed"
        doc.last_error = error[:MAX_REASON_CHARS]
        doc.skip_reason = None
        sp.set(outcome="failed", mime_type=content.mime_type)
        await _refresh_counters(session, source.id)
        after.add(discard_new_object)
        log.warning(
            "document_parse_failed",
            source_id=str(source.id),
            external_id=ref.external_id,
            mime_type=content.mime_type,
            error_type=error,
        )
        return

    chunks = chunk_document(
        ref.title,
        parsed,
        target_tokens=settings.chunk_target_tokens,
        overlap_tokens=settings.chunk_overlap_tokens,
    )
    if not chunks:
        sp.set(outcome="skipped", mime_type=content.mime_type, chunks=0)
        await _mark_skipped(ctx, session, source, doc, ref, "no text content", after)
        return
    vectors = await ctx.embedder.embed([c.text for c in chunks])
    if len(vectors) != len(chunks):
        raise RuntimeError("embedder returned the wrong number of vectors")

    # Swap old chunks for new ones inside this transaction: a failure leaves the old ones.
    await session.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    chunk_ids = [uuid.uuid4() for _ in chunks]
    await session.execute(
        pg_insert(Chunk),
        [
            {
                "id": chunk_id,
                "document_id": doc.id,
                "ordinal": chunk.ordinal,
                "text": chunk.text,
                "embedding": vector,
                "token_count": chunk.token_count,
                "embedding_model": ctx.embedder.model,
            }
            for chunk_id, chunk, vector in zip(chunk_ids, chunks, vectors, strict=True)
        ],
    )

    # 9. Entity extraction: optional, capped, best effort (never fails ingestion).
    await _extract_entities(ctx, session, ref, chunks_text=[c.text for c in chunks], ids=chunk_ids)

    doc.version = ref.version
    doc.content_hash = sha
    doc.minio_key = key
    if ref.size_bytes is None:
        doc.size_bytes = len(content.data)
    _mark_indexed(doc, now, reindexed=True)
    sp.set(outcome="indexed", mime_type=content.mime_type, chunks=len(chunks))
    await _refresh_counters(session, source.id)
    if previous_key and previous_key != key:
        after.add(_store_delete(ctx, previous_key))
    log.info(
        "document_indexed",
        source_id=str(source.id),
        external_id=ref.external_id,
        chunks=len(chunks),
        mime_type=content.mime_type,
    )


def _discard(ctx: PipelineContext, key: str, *, keep: str | None) -> Callable[[], Awaitable[None]]:
    async def run() -> None:
        if key != keep:
            await ctx.store.delete(key)

    return run


def _store_delete(ctx: PipelineContext, key: str) -> Callable[[], Awaitable[None]]:
    async def run() -> None:
        await ctx.store.delete(key)

    return run


def _store_delete_prefix(ctx: PipelineContext, prefix: str) -> Callable[[], Awaitable[None]]:
    async def run() -> None:
        await ctx.store.delete_prefix(prefix)

    return run


def _mark_indexed(doc: Document, now: datetime, *, reindexed: bool = False) -> None:
    doc.status = "indexed"
    doc.skip_reason = None
    doc.last_error = None
    doc.deleted_at = None
    if reindexed or doc.indexed_at is None:
        doc.indexed_at = now


async def _mark_skipped(
    ctx: PipelineContext,
    session: AsyncSession,
    source: SourceInfo,
    doc: Document,
    ref: DocumentRef,
    reason: str,
    after: _After,
) -> None:
    """Skipped documents keep their metadata and ACL but no content (chunks, MinIO objects)."""
    await session.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    doc.status = "skipped"
    doc.skip_reason = (reason or "skipped")[:MAX_REASON_CHARS]
    doc.last_error = None
    doc.version = ref.version
    doc.content_hash = None
    doc.minio_key = None
    doc.deleted_at = None
    await _refresh_counters(session, source.id)
    after.add(_store_delete_prefix(ctx, document_prefix(source.id, ref.external_id)))
    log.info(
        "document_skipped",
        source_id=str(source.id),
        external_id=ref.external_id,
        reason=doc.skip_reason,
    )


async def _extract_entities(
    ctx: PipelineContext,
    session: AsyncSession,
    ref: DocumentRef,
    *,
    chunks_text: Sequence[str],
    ids: Sequence[uuid.UUID],
) -> None:
    limit = ctx.settings.entity_max_chunks_per_doc
    if ctx.extractor is None or limit <= 0:
        return
    texts = list(chunks_text[:limit])
    try:
        async with session.begin_nested():
            results = await ctx.extractor.extract(ref.title, texts)
            await store_extractions(session, list(ids[: len(texts)]), results)
    except Exception as exc:
        log.warning(
            "entity_extraction_failed", external_id=ref.external_id, error_type=_error_type(exc)
        )


async def _upsert_folder(
    ctx: PipelineContext,
    session: AsyncSession,
    source: SourceInfo,
    ref: DocumentRef,
    after: _After,
) -> None:
    existing = await session.get(DriveFolder, (source.id, ref.external_id))
    moved = existing is not None and list(existing.parents or []) != list(ref.parents)
    if ref.trashed:
        if existing is not None:
            await session.delete(existing)
            moved = True
    else:
        await _persist_folders(session, source.id, [ref])
    if moved:
        # The ancestry of everything below this folder changed, so levels may have too.
        after.add(lambda: _publish(ctx, JobType.SOURCE_RECLASSIFY, SourceJob(source_id=source.id)))


async def delete_document(ctx: PipelineContext, source_id: uuid.UUID, external_id: str) -> None:
    """Remove a document's content and ACL and mark it deleted (the row stays for audit)."""
    source = await load_source(ctx, source_id, job="document.delete")
    if source is None:
        return
    after = _After()
    async with ctx.session_factory() as session, session.begin():
        await lock_document(session, source_id, external_id)
        await _delete_locked(ctx, session, source_id, external_id, after)
    await after.run()


async def _delete_locked(
    ctx: PipelineContext,
    session: AsyncSession,
    source_id: uuid.UUID,
    external_id: str,
    after: _After,
) -> None:
    folder = await session.get(DriveFolder, (source_id, external_id))
    if folder is not None:
        await session.delete(folder)
        after.add(lambda: _publish(ctx, JobType.SOURCE_RECLASSIFY, SourceJob(source_id=source_id)))

    doc = (
        await session.execute(
            select(Document).where(
                Document.source_id == source_id, Document.external_id == external_id
            )
        )
    ).scalar_one_or_none()
    if doc is None:
        return
    # Chunks cascade to entity mentions and edges.
    await session.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    await session.execute(delete(DocumentAcl).where(DocumentAcl.document_id == doc.id))
    if doc.deleted_at is None:
        doc.deleted_at = _now()
    doc.status = "deleted"
    doc.content_hash = None
    doc.minio_key = None
    doc.last_error = None
    doc.skip_reason = None
    doc.updated_at = _now()
    await _refresh_counters(session, source_id)
    # Also on a repeated delete: this is what makes a retry after a failed cleanup converge.
    after.add(_store_delete_prefix(ctx, document_prefix(source_id, external_id)))
    log.info("document_deleted", source_id=str(source_id), external_id=external_id)


# --- source handlers ----------------------------------------------------------------------------


async def backfill(ctx: PipelineContext, source_id: uuid.UUID) -> None:
    """Enumerate the whole source and enqueue an upsert per item.

    The change cursor is taken *first*: anything that changes while we list is replayed by the
    next poll instead of being lost. It is saved only after everything has been enqueued.
    """
    source = await load_source(ctx, source_id, job="source.backfill")
    if source is None:
        return
    connector = ctx.resolve_connector(source)
    cursor = await connector.start_cursor()

    refs = [ref async for ref in connector.backfill()]
    # Folders are written here rather than queued: upserts run concurrently, and a document's
    # level must not be computed before its ancestors are known.
    async with ctx.session_factory() as session, session.begin():
        await _persist_folders(session, source_id, [r for r in refs if r.is_folder])
    files = [r for r in refs if not r.is_folder]
    for ref in files:
        await _publish(
            ctx,
            JobType.DOCUMENT_UPSERT,
            DocumentUpsertJob(
                source_id=source_id, external_id=ref.external_id, ref=ref.model_dump(mode="json")
            ),
        )

    async with ctx.session_factory() as session, session.begin():
        await _set_state(
            session, source_id, cursor=cursor, last_backfill_at=_now(), last_error=None
        )
    log.info(
        "backfill_enqueued",
        source_id=str(source_id),
        items=len(files),
        folders=len(refs) - len(files),
    )


async def poll_changes(ctx: PipelineContext, source_id: uuid.UUID) -> None:
    """Turn the source's change feed into upsert/delete jobs; one poll per source at a time."""
    source = await load_source(ctx, source_id, job="source.poll_changes")
    if source is None:
        return
    async with source_lock(ctx.engine, source_id) as got:
        if not got:
            log.info("poll_already_running", source_id=str(source_id))
            return
        async with ctx.session_factory() as session:
            state = await session.get(SourceSyncState, source_id)
            cursor = state.cursor if state is not None else None
        if cursor is None:
            # Nothing to diff against yet: do the initial load instead.
            log.info("poll_without_cursor_backfills", source_id=str(source_id))
            await _publish(ctx, JobType.SOURCE_BACKFILL, SourceJob(source_id=source_id))
            return

        connector = ctx.resolve_connector(source)
        page = await connector.changes(cursor)
        # Several changes to one file in a page collapse to the last one.
        latest = {change.external_id: change for change in page.changes}
        for external_id, change in latest.items():
            if change.removed:
                await _publish(
                    ctx,
                    JobType.DOCUMENT_DELETE,
                    DocumentDeleteJob(source_id=source_id, external_id=external_id),
                )
            else:
                snapshot = change.document.model_dump(mode="json") if change.document else None
                await _publish(
                    ctx,
                    JobType.DOCUMENT_UPSERT,
                    DocumentUpsertJob(source_id=source_id, external_id=external_id, ref=snapshot),
                )
        # Saved after publishing: a crash in between replays the page (at-least-once).
        async with ctx.session_factory() as session, session.begin():
            await _set_state(
                session, source_id, cursor=page.next_cursor, last_poll_at=_now(), last_error=None
            )
        log.info("poll_enqueued", source_id=str(source_id), changes=len(latest))


async def reconcile(ctx: PipelineContext, source_id: uuid.UUID) -> None:
    """Full listing: soft-delete what vanished, re-check everything that is still there."""
    source = await load_source(ctx, source_id, job="source.reconcile")
    if source is None:
        return
    connector = ctx.resolve_connector(source)
    refs = [ref async for ref in connector.backfill()]
    seen = {r.external_id for r in refs}
    folders = [r for r in refs if r.is_folder]

    async with ctx.session_factory() as session, session.begin():
        await _persist_folders(session, source_id, folders)
        if seen:
            keep = [f.external_id for f in folders]
            await session.execute(
                delete(DriveFolder).where(
                    DriveFolder.source_id == source_id, DriveFolder.folder_id.not_in(keep)
                )
            )
        live = (
            (
                await session.execute(
                    select(Document.external_id).where(
                        Document.source_id == source_id, Document.deleted_at.is_(None)
                    )
                )
            )
            .scalars()
            .all()
        )
    missing = [external_id for external_id in live if external_id not in seen]
    if not seen and missing:
        # An empty listing over a populated source is far more likely an API problem than a
        # wiped Drive; re-embedding everything would cost real money, so do not delete.
        log.warning("reconcile_empty_listing_ignored", source_id=str(source_id), live=len(missing))
        missing = []
    for external_id in missing:
        await delete_document(ctx, source_id, external_id)

    # Upserts are cheap when nothing changed (ACL sync only) and fix version or ACL drift.
    for ref in refs:
        if ref.is_folder:
            continue
        await _publish(
            ctx,
            JobType.DOCUMENT_UPSERT,
            DocumentUpsertJob(
                source_id=source_id, external_id=ref.external_id, ref=ref.model_dump(mode="json")
            ),
        )

    async with ctx.session_factory() as session, session.begin():
        pruned = await _prune_orphan_entities(session)
        await _set_state(session, source_id, last_reconcile_at=_now(), last_error=None)
    log.info(
        "reconcile_done",
        source_id=str(source_id),
        listed=len(refs),
        deleted=len(missing),
        entities_pruned=pruned,
    )


async def _prune_orphan_entities(session: AsyncSession) -> int:
    result = await session.execute(
        text(
            """
            DELETE FROM brain.entities e
            WHERE NOT EXISTS (SELECT 1 FROM brain.entity_mentions m WHERE m.entity_id = e.id)
              AND NOT EXISTS (SELECT 1 FROM brain.edges g
                              WHERE g.from_entity_id = e.id OR g.to_entity_id = e.id)
            """
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def reclassify(ctx: PipelineContext, source_id: uuid.UUID) -> None:
    """Re-resolve every document's level from the current folder rules. No fetching."""
    source = await load_source(ctx, source_id, job="source.reclassify")
    if source is None:
        return
    changed = 0
    async with ctx.session_factory() as session, session.begin():
        folders = await _folder_parents(session, source_id)
        rows = (
            await session.execute(
                select(Document.id, Document.parents, Document.classification_level).where(
                    Document.source_id == source_id, Document.deleted_at.is_(None)
                )
            )
        ).all()
        for doc_id, parents, current in rows:
            level = resolve_level(
                list(parents or []), folders, source.folder_rules, source.default_level
            )
            if level != current:
                await session.execute(
                    update(Document)
                    .where(Document.id == doc_id)
                    .values(classification_level=level, updated_at=_now())
                )
                changed += 1
    log.info("reclassified", source_id=str(source_id), documents=len(rows), changed=changed)


async def sync_groups(ctx: PipelineContext, source_id: uuid.UUID) -> None:
    """Refresh ``principal_groups`` from the source directory (Workspace service-account mode)."""
    source = await load_source(ctx, source_id, job="source.sync_groups")
    if source is None:
        return
    drive_mode = ctx.effective_drive_mode
    if source.type == "google_drive" and drive_mode not in {"service_account", "fake"}:
        log.info(
            "group_sync_not_available",
            source_id=str(source_id),
            mode=drive_mode,
        )
        return
    connector = ctx.resolve_connector(source)
    memberships = [m async for m in connector.sync_groups()]
    rows = sorted({(m.group_id, m.member_type, m.member_id) for m in memberships})
    group_ids = sorted({r[0] for r in rows})
    async with ctx.session_factory() as session, session.begin():
        if group_ids:
            # Nested groups are stored as member_type='group'; expansion is Phase 3.
            await session.execute(
                delete(PrincipalGroup).where(PrincipalGroup.group_id.in_(group_ids))
            )
            for start in range(0, len(rows), GROUP_INSERT_BATCH):
                await session.execute(
                    pg_insert(PrincipalGroup),
                    [
                        {"group_id": g, "member_type": t, "member_id": m}
                        for g, t, m in rows[start : start + GROUP_INSERT_BATCH]
                    ],
                )
        await _set_state(session, source_id, last_group_sync_at=_now(), last_error=None)
    log.info("groups_synced", source_id=str(source_id), groups=len(group_ids), members=len(rows))


async def record_source_error(
    ctx: PipelineContext, source_id: uuid.UUID, exc: BaseException
) -> None:
    """Best effort: remember the error *type* on the source's sync state."""
    try:
        async with ctx.session_factory() as session, session.begin():
            await _set_state(session, source_id, last_error=_error_type(exc)[:MAX_REASON_CHARS])
    except Exception as inner:
        log.warning("record_source_error_failed", error_type=_error_type(inner))
