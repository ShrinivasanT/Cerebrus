"""Admin Sources API: register, configure, enable and trigger sync of data sources.

The control plane may only read and write ``brain.sources`` and read ``brain.source_sync_state``
(see infra/postgres/bootstrap/roles.sh); it never touches documents or chunks, and nothing here
returns document data (R3/R5).

Ordering of writes and jobs: the database change is committed first, then the job is published.
If publishing fails the change stays in place (it is not rolled back), the failure is logged with
the job type, and the caller gets 503 ``queue unavailable``; retrying the sync/reconcile endpoint
(or toggling enabled) re-publishes. Publishing first would risk a worker acting on a row that
never committed.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.jobs import JobType
from cb_common.logging import get_logger
from cb_common.models import ClassificationLevel, Source, SourceSyncState, User
from cb_connectors import InvalidConnectorConfigError, UnknownConnectorError, registry
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, SessionDep, require_admin
from control_plane.jobs import Publisher, PublisherDep
from control_plane.schemas.sources import (
    QueuedOut,
    SourceCreate,
    SourceOut,
    SourcePatch,
    SyncStateOut,
    classification_changed,
    config_levels,
)

router = APIRouter(
    prefix="/admin/sources", tags=["admin: sources"], dependencies=[Depends(require_admin)]
)
log = get_logger(__name__)


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)


async def _validate(session: AsyncSession, source_type: str, config: dict[str, object]) -> None:
    """Validate ``config`` against the connector and its levels against the control schema."""
    try:
        validated = registry.validate_config(source_type, config)
    except UnknownConnectorError:
        raise _invalid("unknown source type") from None
    except InvalidConnectorConfigError as exc:
        raise _invalid(str(exc)) from None
    # Use the validated model so connector defaults (e.g. default_level) are checked too.
    wanted = config_levels(validated.model_dump())
    if wanted:
        known = set(
            (
                await session.scalars(
                    select(ClassificationLevel.name).where(ClassificationLevel.name.in_(wanted))
                )
            ).all()
        )
        unknown = sorted(wanted - known)
        if unknown:
            raise _invalid(f"unknown classification level: {', '.join(unknown)}")


async def _document_counts(
    session: AsyncSession, source_id: uuid.UUID | None = None
) -> dict[uuid.UUID, dict[str, int]]:
    """Documents per status for each source (or one), via the SECURITY DEFINER function: the
    control plane has no access to the documents table itself."""
    query = "SELECT source_id, status, count FROM brain.source_document_counts()"
    if source_id is None:
        rows = (await session.execute(text(query))).all()
    else:
        rows = (
            await session.execute(
                text(query + " WHERE source_id = :source_id").bindparams(source_id=source_id)
            )
        ).all()
    counts: dict[uuid.UUID, dict[str, int]] = {}
    for sid, doc_status, n in rows:
        counts.setdefault(sid, {})[str(doc_status)] = int(n)
    return counts


def _out(
    source: Source, sync: SourceSyncState | None, document_counts: dict[str, int] | None = None
) -> SourceOut:
    return SourceOut(
        id=source.id,
        type=source.type,
        name=source.name,
        config=source.config,
        enabled=source.enabled,
        created_at=source.created_at,
        sync=SyncStateOut.model_validate(sync, from_attributes=True) if sync else None,
        document_counts=document_counts or {},
    )


async def _load(
    session: AsyncSession, source_id: uuid.UUID
) -> tuple[Source, SourceSyncState | None]:
    source = await session.get(Source, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    return source, await session.get(SourceSyncState, source_id)


def _snapshot(s: Source) -> dict[str, object]:
    return {"type": s.type, "name": s.name, "enabled": s.enabled, "config": s.config}


async def _publish(publisher: Publisher, jobs: list[JobType], source_id: uuid.UUID) -> None:
    """Publish after the commit. Failure leaves the committed change in place (see module doc)."""
    for job in jobs:
        try:
            await publisher.publish_source_job(job, source_id)
        except Exception as exc:
            log.error(
                "job_publish_failed",
                job_type=job.value,
                source_id=str(source_id),
                error_type=type(exc).__name__,
            )
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "queue unavailable") from None


@router.get("", response_model=list[SourceOut])
async def list_sources(session: SessionDep) -> list[SourceOut]:
    stmt = (
        select(Source, SourceSyncState)
        .outerjoin(SourceSyncState, SourceSyncState.source_id == Source.id)
        .order_by(Source.created_at, Source.id)
    )
    rows = (await session.execute(stmt)).all()
    counts = await _document_counts(session)
    return [_out(s, sync, counts.get(s.id)) for s, sync in rows]


@router.get("/{source_id}", response_model=SourceOut)
async def get_source(source_id: uuid.UUID, session: SessionDep) -> SourceOut:
    source, sync = await _load(session, source_id)
    counts = await _document_counts(session, source_id)
    return _out(source, sync, counts.get(source_id))


@router.post("", response_model=SourceOut, status_code=status.HTTP_201_CREATED)
async def create_source(
    body: SourceCreate, session: SessionDep, admin: AdminUser, publisher: PublisherDep
) -> SourceOut:
    await _validate(session, body.type, body.config)
    source = Source(type=body.type, name=body.name, config=body.config, enabled=body.enabled)
    session.add(source)
    await session.flush()
    await record_audit(
        session,
        actor_id=admin.id,
        action="source.create",
        target_type="source",
        target_id=source.id,
        metadata=_snapshot(source),
    )
    await session.commit()
    await session.refresh(source)
    out = _out(source, None)
    if source.enabled:
        await _publish(publisher, [JobType.SOURCE_BACKFILL], source.id)
    return out


@router.patch("/{source_id}", response_model=SourceOut)
async def patch_source(
    source_id: uuid.UUID,
    body: SourcePatch,
    session: SessionDep,
    admin: AdminUser,
    publisher: PublisherDep,
) -> SourceOut:
    source, sync = await _load(session, source_id)
    changes = body.model_dump(exclude_unset=True)
    for field in ("name", "config", "enabled"):
        if field in changes and changes[field] is None:
            raise _invalid(f"{field} must not be null")

    before = _snapshot(source)
    old_config = dict(source.config)
    jobs: list[JobType] = []
    if "config" in changes:
        # Validate before mutating the ORM object so a bad config never autoflushes.
        await _validate(session, source.type, changes["config"])
        if classification_changed(old_config, changes["config"]):
            jobs.append(JobType.SOURCE_RECLASSIFY)
    if changes.get("enabled") is True and not source.enabled:
        jobs.insert(0, JobType.SOURCE_BACKFILL)

    for field, value in changes.items():
        setattr(source, field, value)
    await record_audit(
        session,
        actor_id=admin.id,
        action="source.update",
        target_type="source",
        target_id=source.id,
        metadata={
            "before": before,
            "after": _snapshot(source),
            "jobs": [j.value for j in jobs],
        },
    )
    await session.commit()
    await session.refresh(source)
    out = _out(source, sync, (await _document_counts(session, source.id)).get(source.id))
    await _publish(publisher, jobs, source.id)
    return out


async def _trigger(
    source_id: uuid.UUID,
    job: JobType,
    action: str,
    session: AsyncSession,
    admin: User,
    publisher: Publisher,
) -> QueuedOut:
    source, _ = await _load(session, source_id)
    await record_audit(
        session,
        actor_id=admin.id,
        action=action,
        target_type="source",
        target_id=source.id,
        metadata={"job": job.value},
    )
    await session.commit()
    await _publish(publisher, [job], source_id)
    return QueuedOut(queued=job.value)


@router.post("/{source_id}/sync", response_model=QueuedOut, status_code=status.HTTP_202_ACCEPTED)
async def sync_source(
    source_id: uuid.UUID, session: SessionDep, admin: AdminUser, publisher: PublisherDep
) -> QueuedOut:
    return await _trigger(
        source_id, JobType.SOURCE_BACKFILL, "source.sync", session, admin, publisher
    )


@router.post(
    "/{source_id}/reconcile", response_model=QueuedOut, status_code=status.HTTP_202_ACCEPTED
)
async def reconcile_source(
    source_id: uuid.UUID, session: SessionDep, admin: AdminUser, publisher: PublisherDep
) -> QueuedOut:
    return await _trigger(
        source_id, JobType.SOURCE_RECONCILE, "source.reconcile", session, admin, publisher
    )
