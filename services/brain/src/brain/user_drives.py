"""Users' own Google Drives (Phase 7), indexed into the shared "User Drives" source.

Every connected user has a row in ``brain.user_drive_cursors``. Their Drive is listed and polled
with their own token; each file becomes a document on the one ``google_drive_users`` source,
which keeps ``UNIQUE (source_id, external_id)``: a file several users can see is fetched,
chunked and embedded once. ``brain.document_fetchers`` records who can read each document. A
fetch tries the reporting user, then any other fetcher; a 401/403 marks that user's connection
``error`` in the control plane and moves on. A document with no fetchers left is deleted. ACLs
come from the Drive permissions exactly as for the org source, so a colleague a file is shared
with can find it too, and nobody else.

Credentials come from the control plane (``GET /internal/v1/drive-credentials/{user}``, brain
config token) and stay in memory only. In fake Drive mode a user sees the demo files that name
them directly in a permission (their "own" slice of the corpus), so the flow runs offline.

Nothing here logs file names, content or tokens: only user ids, counts and error types.
"""

from __future__ import annotations

import contextlib
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from brain import pipeline
from brain.db import lock_document
from brain.pipeline import PipelineContext, SourceInfo
from cb_common.jobs import DocumentUpsertJob, JobType, UserDriveJob, job_envelope
from cb_common.logging import get_logger
from cb_common.models import Document, DocumentFetcher, Source, UserDriveCursor
from cb_connectors import DocumentRef
from cb_connectors.google_drive import (
    ChangesResult,
    DriveApiError,
    DriveAuthError,
    DriveClient,
    DriveNotFoundError,
    UserDrivesConnector,
    build_drive_client,
)

log = get_logger(__name__)

SOURCE_TYPE = "google_drive_users"
CLIENT_TTL_SECONDS = 600.0
CREDENTIALS_TIMEOUT_SECONDS = 10.0

# The connected user whose DriveClient the connector factory hands out for this task.
current_fetcher: ContextVar[uuid.UUID | None] = ContextVar("user_drive_fetcher", default=None)


class CredentialsUnavailableError(Exception):
    """The control plane could not be asked (not configured, unreachable, 5xx)."""


# --- credentials ------------------------------------------------------------------------------


@dataclass(frozen=True)
class DriveCredentials:
    mode: Literal["fake", "oauth"]
    email: str
    token: Mapping[str, Any] | None = None


class CredentialsClient:
    """The control plane's internal Drive-credentials API, with the brain's config token."""

    def __init__(self, base_url: str | None, token: str | None) -> None:
        self._base = (base_url or "").rstrip("/")
        self._token = token or ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> CredentialsClient:
        return cls(env.get("CONTROL_PLANE_URL"), env.get("CONFIG_TOKEN_BRAIN"))

    def _headers(self) -> dict[str, str]:
        if not self._base or not self._token:
            raise CredentialsUnavailableError("control plane url or brain token not set")
        return {"Authorization": f"Bearer {self._token}"}

    async def get(self, user_id: uuid.UUID) -> DriveCredentials | None:
        """None when the user is not (or no longer) connected."""
        headers = self._headers()
        try:
            async with httpx.AsyncClient(timeout=CREDENTIALS_TIMEOUT_SECONDS) as client:
                resp = await client.get(
                    f"{self._base}/internal/v1/drive-credentials/{user_id}", headers=headers
                )
        except httpx.HTTPError as exc:
            raise CredentialsUnavailableError(type(exc).__name__) from None
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise CredentialsUnavailableError(f"status {resp.status_code}")
        data = resp.json()
        return DriveCredentials(
            mode=data["mode"], email=str(data["email"]).lower(), token=data.get("token")
        )

    async def report(self, user_id: uuid.UUID, *, ok: bool, error: str | None = None) -> None:
        """Best effort: tell the control plane a token stopped (or started) working."""
        try:
            async with httpx.AsyncClient(timeout=CREDENTIALS_TIMEOUT_SECONDS) as client:
                await client.post(
                    f"{self._base}/internal/v1/drive-credentials/{user_id}/status",
                    headers=self._headers(),
                    json={"ok": ok, "error": error},
                )
        except (httpx.HTTPError, CredentialsUnavailableError) as exc:
            log.warning("user_drive_status_report_failed", error_type=type(exc).__name__)


# --- fake mode: a persona's slice of the demo corpus ------------------------------------------


class PersonaDriveClient:
    """The shared fake Drive as one demo persona sees *their own* files: those whose
    permissions name the persona directly (not via a group, domain or link)."""

    def __init__(self, inner: DriveClient, email: str) -> None:
        self._inner = inner
        self._email = email.lower()

    async def _visible(self, file_id: str) -> bool:
        try:
            perms = await self._inner.list_permissions(file_id)
        except DriveApiError:
            return False
        return any(
            p.get("type") == "user" and str(p.get("emailAddress", "")).lower() == self._email
            for p in perms
        )

    async def crawler_identity(self) -> str:
        return self._email

    async def get_start_page_token(self) -> str:
        return await self._inner.get_start_page_token()

    async def list_changes(self, page_token: str) -> ChangesResult:
        page = await self._inner.list_changes(page_token)
        changes: list[dict[str, Any]] = []
        for change in page.changes:
            file_id = str(change.get("fileId"))
            if change.get("removed") or not await self._visible(file_id):
                changes.append({"fileId": file_id, "removed": True})
            else:
                changes.append(change)
        return ChangesResult(
            changes=changes,
            next_page_token=page.next_page_token,
            new_start_page_token=page.new_start_page_token,
        )

    async def iter_files(self, drive_id: str | None = None) -> AsyncIterator[dict[str, Any]]:
        async for item in self._inner.iter_files(drive_id):
            if item.get("mimeType") != "application/vnd.google-apps.folder" and await self._visible(
                str(item["id"])
            ):
                yield item

    async def get_file(self, file_id: str) -> dict[str, Any] | None:
        return await self._inner.get_file(file_id) if await self._visible(file_id) else None

    async def export_file(self, file_id: str, mime_type: str) -> bytes:
        if not await self._visible(file_id):
            raise DriveNotFoundError(404, "notFound")
        return await self._inner.export_file(file_id, mime_type)

    async def download_file(self, file_id: str) -> bytes:
        if not await self._visible(file_id):
            raise DriveNotFoundError(404, "notFound")
        return await self._inner.download_file(file_id)

    async def list_permissions(self, file_id: str) -> list[dict[str, Any]]:
        if not await self._visible(file_id):
            raise DriveNotFoundError(404, "notFound")
        return await self._inner.list_permissions(file_id)

    async def watch_changes(
        self, page_token: str, channel_id: str, token: str, address: str
    ) -> dict[str, Any]:
        raise DriveApiError(400, "pushNotSupported")

    async def stop_channel(self, channel_id: str, resource_id: str) -> None:
        return None

    async def iter_groups(self) -> AsyncIterator[dict[str, Any]]:
        return
        yield  # pragma: no cover

    async def iter_group_members(self, group_key: str) -> AsyncIterator[dict[str, Any]]:
        return
        yield  # pragma: no cover


# --- per-user clients -------------------------------------------------------------------------


class UserDriveClients:
    """A ``DriveClient`` per connected user, built from their credentials and kept for a few
    minutes (tokens live in memory only). ``prepare`` is async (it asks the control plane);
    the connector factory then reads the prepared client synchronously."""

    def __init__(
        self,
        credentials: CredentialsClient,
        fake_drive: Callable[[], DriveClient],
        *,
        max_concurrency: int = 4,
    ) -> None:
        self.credentials = credentials
        self._fake_drive = fake_drive
        self._max_concurrency = max_concurrency
        self._clients: dict[uuid.UUID, tuple[float, DriveClient]] = {}

    async def prepare(self, user_id: uuid.UUID) -> DriveClient | None:
        """The user's client, or None when they are not connected. Raises
        ``CredentialsUnavailableError`` and ``DriveAuthError`` (unusable stored token)."""
        now = time.monotonic()
        cached = self._clients.get(user_id)
        if cached is not None and now - cached[0] < CLIENT_TTL_SECONDS:
            return cached[1]
        creds = await self.credentials.get(user_id)
        if creds is None:
            self._clients.pop(user_id, None)
            return None
        client: DriveClient
        if creds.mode == "fake":
            client = PersonaDriveClient(self._fake_drive(), creds.email)
        else:
            client = build_drive_client(
                "oauth", oauth_token_info=creds.token, max_concurrency=self._max_concurrency
            )
        self._clients[user_id] = (now, client)
        return client

    def forget(self, user_id: uuid.UUID) -> None:
        self._clients.pop(user_id, None)

    def prepared(self, user_id: uuid.UUID) -> DriveClient:
        """For the connector factory, after ``prepare``."""
        found = self._clients.get(user_id)
        if found is None:
            raise DriveAuthError("no prepared Drive client for this user")
        return found[1]


@contextlib.contextmanager
def acting_as(user_id: uuid.UUID) -> Any:
    token = current_fetcher.set(user_id)
    try:
        yield
    finally:
        current_fetcher.reset(token)


def _is_auth_failure(exc: BaseException) -> bool:
    """A token that no longer works for this user (revoked, expired consent, lost access)."""
    if isinstance(exc, DriveAuthError):
        return True
    if isinstance(exc, DriveApiError) and exc.status in (401, 403):
        return True
    return type(exc).__name__ == "RefreshError"  # google.auth.exceptions.RefreshError


# --- helpers ----------------------------------------------------------------------------------


def _clients(ctx: PipelineContext) -> UserDriveClients:
    found = ctx.user_drives
    if not isinstance(found, UserDriveClients):
        raise CredentialsUnavailableError("user drives are not configured in this process")
    return found


async def user_drives_source(ctx: PipelineContext) -> SourceInfo | None:
    async with ctx.session_factory() as session:
        row = (
            (
                await session.execute(
                    select(Source).where(Source.type == SOURCE_TYPE).order_by(Source.created_at)
                )
            )
            .scalars()
            .first()
        )
    if row is None or not row.enabled:
        return None
    return SourceInfo(id=row.id, type=row.type, name=row.name, config=dict(row.config or {}))


async def _connector(
    ctx: PipelineContext, source: SourceInfo, user_id: uuid.UUID
) -> UserDrivesConnector | None:
    client = await _clients(ctx).prepare(user_id)
    if client is None:
        return None
    return UserDrivesConnector(source.config, client, max_bytes=ctx.settings.max_file_bytes)


async def _set_cursor(user_id: uuid.UUID, ctx: PipelineContext, **values: Any) -> None:
    values["updated_at"] = datetime.now(UTC)
    stmt = pg_insert(UserDriveCursor).values(user_id=user_id, **values)
    async with ctx.session_factory() as session, session.begin():
        await session.execute(
            stmt.on_conflict_do_update(index_elements=[UserDriveCursor.user_id], set_=values)
        )


async def _publish_upsert(
    ctx: PipelineContext, source_id: uuid.UUID, ref: DocumentRef, user_id: uuid.UUID
) -> None:
    await ctx.publisher.publish(
        job_envelope(
            JobType.DOCUMENT_UPSERT,
            DocumentUpsertJob(
                source_id=source_id,
                external_id=ref.external_id,
                ref=ref.model_dump(mode="json"),
                fetcher_user_id=user_id,
            ),
        )
    )


async def _fetchers(
    ctx: PipelineContext, source_id: uuid.UUID, external_id: str
) -> list[uuid.UUID]:
    async with ctx.session_factory() as session:
        rows = await session.execute(
            select(DocumentFetcher.user_id)
            .join(Document, Document.id == DocumentFetcher.document_id)
            .where(Document.source_id == source_id, Document.external_id == external_id)
            .order_by(DocumentFetcher.created_at)
        )
        return [r.user_id for r in rows]


async def _add_fetcher(
    ctx: PipelineContext, source_id: uuid.UUID, external_id: str, user_id: uuid.UUID
) -> None:
    async with ctx.session_factory() as session, session.begin():
        doc_id = await session.scalar(
            select(Document.id).where(
                Document.source_id == source_id,
                Document.external_id == external_id,
                Document.deleted_at.is_(None),
            )
        )
        if doc_id is not None:
            await session.execute(
                pg_insert(DocumentFetcher)
                .values(document_id=doc_id, user_id=user_id)
                .on_conflict_do_nothing()
            )


async def drop_fetcher(
    ctx: PipelineContext, source_id: uuid.UUID, external_id: str, user_id: uuid.UUID
) -> bool:
    """``user_id`` can no longer read the document. Deletes it when nobody else can.
    Returns whether the document was deleted."""
    async with ctx.session_factory() as session, session.begin():
        await lock_document(session, source_id, external_id)
        doc_id = await session.scalar(
            select(Document.id).where(
                Document.source_id == source_id, Document.external_id == external_id
            )
        )
        if doc_id is None:
            return False
        result = await session.execute(
            delete(DocumentFetcher).where(
                DocumentFetcher.document_id == doc_id, DocumentFetcher.user_id == user_id
            )
        )
        was_fetcher = bool(getattr(result, "rowcount", 0))
        left = await session.scalar(
            select(func.count())
            .select_from(DocumentFetcher)
            .where(DocumentFetcher.document_id == doc_id)
        )
    if was_fetcher and not left:
        await pipeline.delete_document(ctx, source_id, external_id)
        return True
    return False


# --- job handlers -----------------------------------------------------------------------------


async def backfill(ctx: PipelineContext, user_id: uuid.UUID) -> None:
    """List the user's Drive and queue an upsert per file (cursor taken first, as for sources)."""
    source = await user_drives_source(ctx)
    if source is None:
        return
    connector = await _connector(ctx, source, user_id)
    if connector is None:
        log.info("user_drive_not_connected", user_id=str(user_id), job="backfill")
        return
    cursor = await connector.start_cursor()
    files = [ref async for ref in connector.backfill() if not ref.is_folder]
    for ref in files:
        await _publish_upsert(ctx, source.id, ref, user_id)
    await _set_cursor(
        user_id, ctx, page_token=cursor, last_backfill_at=datetime.now(UTC), last_error=None
    )
    log.info("user_drive_backfill_enqueued", user_id=str(user_id), items=len(files))


async def poll(ctx: PipelineContext, user_id: uuid.UUID) -> None:
    source = await user_drives_source(ctx)
    if source is None:
        return
    async with ctx.session_factory() as session:
        state = await session.get(UserDriveCursor, user_id)
    if state is None:
        return  # disconnected
    if state.page_token is None:
        await ctx.publisher.publish(
            job_envelope(JobType.USER_DRIVE_BACKFILL, UserDriveJob(user_id=user_id))
        )
        return
    connector = await _connector(ctx, source, user_id)
    if connector is None:
        return
    page = await connector.changes(state.page_token)
    latest = {change.external_id: change for change in page.changes}
    for external_id, change in latest.items():
        if change.removed or change.document is None or change.document.trashed:
            await drop_fetcher(ctx, source.id, external_id, user_id)
        elif not change.document.is_folder:
            await _publish_upsert(ctx, source.id, change.document, user_id)
    await _set_cursor(
        user_id, ctx, page_token=page.next_cursor, last_poll_at=datetime.now(UTC), last_error=None
    )
    log.info("user_drive_poll_enqueued", user_id=str(user_id), changes=len(latest))


async def reconcile(ctx: PipelineContext, user_id: uuid.UUID) -> None:
    """Full listing: re-check what the user sees, drop them as a fetcher of what they don't."""
    source = await user_drives_source(ctx)
    if source is None:
        return
    connector = await _connector(ctx, source, user_id)
    if connector is None:
        return
    files = [ref async for ref in connector.backfill() if not ref.is_folder]
    seen = {r.external_id for r in files}
    async with ctx.session_factory() as session:
        mine = list(
            await session.scalars(
                select(Document.external_id)
                .join(DocumentFetcher, DocumentFetcher.document_id == Document.id)
                .where(Document.source_id == source.id, DocumentFetcher.user_id == user_id)
            )
        )
    gone = [e for e in mine if e not in seen]
    if not seen and gone:
        # An empty listing is far more likely an API problem than an emptied Drive.
        log.warning("user_drive_empty_listing_ignored", user_id=str(user_id), live=len(gone))
        gone = []
    for external_id in gone:
        await drop_fetcher(ctx, source.id, external_id, user_id)
    for ref in files:
        await _publish_upsert(ctx, source.id, ref, user_id)
    await _set_cursor(user_id, ctx, last_reconcile_at=datetime.now(UTC), last_error=None)
    log.info("user_drive_reconciled", user_id=str(user_id), listed=len(files), dropped=len(gone))


async def disconnect(ctx: PipelineContext, user_id: uuid.UUID) -> None:
    """Forget the user's cursor and fetcher rows; delete what only they could read."""
    with contextlib.suppress(CredentialsUnavailableError):
        _clients(ctx).forget(user_id)
    source = await user_drives_source(ctx)
    async with ctx.session_factory() as session, session.begin():
        await session.execute(delete(UserDriveCursor).where(UserDriveCursor.user_id == user_id))
    if source is None:
        return
    async with ctx.session_factory() as session:
        mine = list(
            await session.scalars(
                select(Document.external_id)
                .join(DocumentFetcher, DocumentFetcher.document_id == Document.id)
                .where(Document.source_id == source.id, DocumentFetcher.user_id == user_id)
            )
        )
    deleted = 0
    for external_id in mine:
        deleted += await drop_fetcher(ctx, source.id, external_id, user_id)
    log.info("user_drive_disconnected", user_id=str(user_id), documents=len(mine), deleted=deleted)


async def upsert_document(ctx: PipelineContext, job: DocumentUpsertJob) -> None:
    """``document.upsert`` on the User Drives source: read the file as the reporting user, else
    as any other fetcher. Never deletes because one user lost access; ``drop_fetcher`` decides."""
    candidates = list(
        dict.fromkeys(
            [
                *([job.fetcher_user_id] if job.fetcher_user_id else []),
                *await _fetchers(ctx, job.source_id, job.external_id),
            ]
        )
    )
    clients = _clients(ctx)
    for user_id in candidates:
        try:
            client = await clients.prepare(user_id)
        except DriveAuthError:
            await clients.credentials.report(user_id, ok=False, error="auth_failed")
            continue
        if client is None:  # disconnected since
            await drop_fetcher(ctx, job.source_id, job.external_id, user_id)
            continue
        connector = UserDrivesConnector({}, client, max_bytes=ctx.settings.max_file_bytes)
        try:
            ref = await connector.get_document(job.external_id)
            if ref is None or ref.trashed:
                await drop_fetcher(ctx, job.source_id, job.external_id, user_id)
                continue
            with acting_as(user_id):
                await pipeline.upsert_document(
                    ctx, job.source_id, job.external_id, ref.model_dump(mode="json")
                )
        except Exception as exc:
            if not _is_auth_failure(exc):
                raise
            log.warning(
                "user_drive_fetch_denied", user_id=str(user_id), error_type=type(exc).__name__
            )
            clients.forget(user_id)
            await clients.credentials.report(user_id, ok=False, error="auth_failed")
            continue
        await _add_fetcher(ctx, job.source_id, job.external_id, user_id)
        return
    log.info("user_drive_no_fetcher", source_id=str(job.source_id), candidates=len(candidates))


async def connected_users(ctx: PipelineContext) -> list[UserDriveCursor]:
    async with ctx.session_factory() as session:
        return list(
            await session.scalars(select(UserDriveCursor).order_by(UserDriveCursor.user_id))
        )


__all__ = [
    "SOURCE_TYPE",
    "CredentialsClient",
    "CredentialsUnavailableError",
    "DriveCredentials",
    "PersonaDriveClient",
    "UserDriveClients",
    "acting_as",
    "backfill",
    "connected_users",
    "current_fetcher",
    "disconnect",
    "drop_fetcher",
    "poll",
    "reconcile",
    "upsert_document",
    "user_drives_source",
]
