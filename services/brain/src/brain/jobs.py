"""Job dispatch: ``MessageEnvelope`` -> typed payload -> pipeline handler.

Error policy (see ``cb_common.queue``):

* unknown job types and invalid payloads are logged and acknowledged (retrying cannot help);
* expected per-document failures are recorded on the document by the pipeline and acknowledged;
* a source whose connector type or config is unusable is logged, recorded and acknowledged;
* anything else propagates, so the queue client retries and finally dead-letters the message.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError

from brain import pipeline, user_drives
from brain.pipeline import PipelineContext
from cb_common.jobs import (
    DocumentDeleteJob,
    DocumentUpsertJob,
    JobType,
    SourceJob,
    UserDriveJob,
    job_envelope,
    parse_job,
)
from cb_common.logging import get_logger, trace_id_var
from cb_common.queue import Handler, MessageEnvelope
from cb_common.spans import SpanHandle
from cb_connectors import InvalidConnectorConfigError, UnknownConnectorError
from cb_connectors.google_drive import DriveAuthError

log = get_logger(__name__)

# Misconfigured sources never fix themselves on retry.
# Missing or unusable Drive credentials are fixed in the dashboard, not by retrying.
_PERMANENT_SOURCE_ERRORS = (UnknownConnectorError, InvalidConnectorConfigError, DriveAuthError)


# Source-level jobs on the "User Drives" source run once per connected user instead.
_PER_USER: dict[JobType, JobType] = {
    JobType.SOURCE_BACKFILL: JobType.USER_DRIVE_BACKFILL,
    JobType.SOURCE_POLL_CHANGES: JobType.USER_DRIVE_POLL,
    JobType.SOURCE_RECONCILE: JobType.USER_DRIVE_RECONCILE,
}
_user_drives_source_id: list[uuid.UUID] = []  # cached: the seeded source never changes id


async def _is_user_drives(ctx: PipelineContext, source_id: uuid.UUID) -> bool:
    if not _user_drives_source_id:
        source = await user_drives.user_drives_source(ctx)
        if source is None:
            return False
        _user_drives_source_id.append(source.id)
    return source_id == _user_drives_source_id[0]


async def _run_user_drive(ctx: PipelineContext, job_type: JobType, payload: UserDriveJob) -> None:
    match job_type:
        case JobType.USER_DRIVE_BACKFILL:
            await user_drives.backfill(ctx, payload.user_id)
        case JobType.USER_DRIVE_POLL:
            await user_drives.poll(ctx, payload.user_id)
        case JobType.USER_DRIVE_RECONCILE:
            await user_drives.reconcile(ctx, payload.user_id)
        case JobType.USER_DRIVE_DISCONNECT:
            await user_drives.disconnect(ctx, payload.user_id)


async def _fan_out(ctx: PipelineContext, job_type: JobType) -> None:
    per_user = _PER_USER.get(job_type)
    if per_user is None:  # reclassify / group sync: nothing per user to do
        return
    for row in await user_drives.connected_users(ctx):
        await ctx.publisher.publish(job_envelope(per_user, UserDriveJob(user_id=row.user_id)))


async def _run(ctx: PipelineContext, job_type: JobType, payload: object) -> uuid.UUID | None:
    """Run the handler for ``job_type``; returns the job's source id for error bookkeeping."""
    if isinstance(payload, UserDriveJob):
        await _run_user_drive(ctx, job_type, payload)
        return None
    match job_type:
        case JobType.DOCUMENT_UPSERT:
            assert isinstance(payload, DocumentUpsertJob)
            if payload.fetcher_user_id is not None or await _is_user_drives(ctx, payload.source_id):
                await user_drives.upsert_document(ctx, payload)
            else:
                await pipeline.upsert_document(
                    ctx, payload.source_id, payload.external_id, payload.ref
                )
            return payload.source_id
        case JobType.DOCUMENT_DELETE:
            assert isinstance(payload, DocumentDeleteJob)
            await pipeline.delete_document(ctx, payload.source_id, payload.external_id)
            return payload.source_id
    assert isinstance(payload, SourceJob)
    source_id = payload.source_id
    if await _is_user_drives(ctx, source_id) and job_type != JobType.SOURCE_RECLASSIFY:
        await _fan_out(ctx, job_type)
        return source_id
    match job_type:
        case JobType.SOURCE_BACKFILL:
            await pipeline.backfill(ctx, source_id)
        case JobType.SOURCE_POLL_CHANGES:
            await pipeline.poll_changes(ctx, source_id)
        case JobType.SOURCE_RECONCILE:
            await pipeline.reconcile(ctx, source_id)
        case JobType.SOURCE_RECLASSIFY:
            await pipeline.reclassify(ctx, source_id)
        case JobType.SOURCE_SYNC_GROUPS:
            await pipeline.sync_groups(ctx, source_id)
    return source_id


def _source_id_of(envelope: MessageEnvelope) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(envelope.payload.get("source_id")))
    except ValueError:
        return None


async def handle_envelope(ctx: PipelineContext, envelope: MessageEnvelope) -> None:
    """Dispatch one message. Returns normally to acknowledge; raises to retry."""
    try:
        parsed = parse_job(envelope)
    except ValidationError:
        log.error("job_payload_invalid", job_type=envelope.type, message_id=str(envelope.id))
        return
    if parsed is None:
        log.warning("job_type_unknown", job_type=envelope.type, message_id=str(envelope.id))
        return
    job_type, payload = parsed
    log.info("job_started", job_type=job_type.value, message_id=str(envelope.id))
    # The job continues the trace of whoever enqueued it.
    token = trace_id_var.set(envelope.trace_id)
    try:
        source_id = _source_id_of(envelope)
        attrs: dict[str, Any] = {"source_id": str(source_id)} if source_id is not None else {}
        async with ctx.spans.span("ingest.job", job_type=job_type.value, **attrs) as sp:
            await _guarded_run(ctx, job_type, payload, envelope, sp)
    finally:
        trace_id_var.reset(token)
    log.info("job_done", job_type=job_type.value, message_id=str(envelope.id))


async def _guarded_run(
    ctx: PipelineContext,
    job_type: JobType,
    payload: object,
    envelope: MessageEnvelope,
    sp: SpanHandle,
) -> None:
    try:
        await _run(ctx, job_type, payload)
    except _PERMANENT_SOURCE_ERRORS as exc:
        source_id = _source_id_of(envelope)
        log.error(
            "job_source_misconfigured", job_type=job_type.value, error_type=type(exc).__name__
        )
        sp.fail(getattr(exc, "code", type(exc).__name__))
        if source_id is not None:
            await pipeline.record_source_error(ctx, source_id, exc)
    except Exception as exc:
        source_id = _source_id_of(envelope)
        if source_id is not None:
            await pipeline.record_source_error(ctx, source_id, exc)
        raise


def make_handler(ctx: PipelineContext) -> Handler:
    """The callback ``QueueClient.consume`` expects."""

    async def handler(envelope: MessageEnvelope) -> None:
        await handle_envelope(ctx, envelope)

    return handler
