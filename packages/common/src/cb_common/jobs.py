"""Ingestion job types and payloads carried on the ``ingestion_jobs`` queue.

Producers: the control plane (backfill, reconcile, reclassify), the event receiver (poll after a
push notice), the scheduler (periodic jobs) and the brain worker itself (per-document jobs).
Consumer: the brain worker. ``MessageEnvelope.type`` is one of the ``JobType`` values and
``payload`` validates against the matching model in ``PAYLOADS``.
"""

import uuid
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from cb_common.queue import MessageEnvelope

INGESTION_QUEUE = "ingestion_jobs"


class JobType(StrEnum):
    SOURCE_BACKFILL = "source.backfill"
    SOURCE_POLL_CHANGES = "source.poll_changes"
    SOURCE_RECONCILE = "source.reconcile"
    SOURCE_RECLASSIFY = "source.reclassify"
    SOURCE_SYNC_GROUPS = "source.sync_groups"
    DOCUMENT_UPSERT = "document.upsert"
    DOCUMENT_DELETE = "document.delete"
    # Phase 7: one connected user's own Drive, indexed into the shared "User Drives" source.
    USER_DRIVE_BACKFILL = "user_drive.backfill"
    USER_DRIVE_POLL = "user_drive.poll"
    USER_DRIVE_RECONCILE = "user_drive.reconcile"
    USER_DRIVE_DISCONNECT = "user_drive.disconnect"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceJob(_Payload):
    source_id: uuid.UUID


class DocumentUpsertJob(_Payload):
    source_id: uuid.UUID
    external_id: str
    # Optional metadata snapshot (a ``cb_connectors.DocumentRef`` dump) taken from the change
    # feed or listing, so the worker can skip a ``get_document`` round trip. If absent, the
    # worker fetches current metadata itself.
    ref: dict[str, Any] | None = None
    # "User Drives" only: the connected user whose Drive reported the document. The worker reads
    # the file with that user's token (or any other fetcher's) and records them as a fetcher.
    fetcher_user_id: uuid.UUID | None = None


class DocumentDeleteJob(_Payload):
    source_id: uuid.UUID
    external_id: str


class UserDriveJob(_Payload):
    user_id: uuid.UUID


PAYLOADS: dict[JobType, type[_Payload]] = {
    JobType.SOURCE_BACKFILL: SourceJob,
    JobType.SOURCE_POLL_CHANGES: SourceJob,
    JobType.SOURCE_RECONCILE: SourceJob,
    JobType.SOURCE_RECLASSIFY: SourceJob,
    JobType.SOURCE_SYNC_GROUPS: SourceJob,
    JobType.DOCUMENT_UPSERT: DocumentUpsertJob,
    JobType.DOCUMENT_DELETE: DocumentDeleteJob,
    JobType.USER_DRIVE_BACKFILL: UserDriveJob,
    JobType.USER_DRIVE_POLL: UserDriveJob,
    JobType.USER_DRIVE_RECONCILE: UserDriveJob,
    JobType.USER_DRIVE_DISCONNECT: UserDriveJob,
}


def job_envelope(
    job_type: JobType, payload: _Payload, trace_id: str | None = None
) -> MessageEnvelope:
    """Build an envelope after checking the payload model matches the job type."""
    expected = PAYLOADS[job_type]
    if not isinstance(payload, expected):
        raise TypeError(f"{job_type} expects {expected.__name__}, got {type(payload).__name__}")
    return MessageEnvelope.new(job_type.value, payload.model_dump(mode="json"), trace_id=trace_id)


def parse_job(envelope: MessageEnvelope) -> tuple[JobType, _Payload] | None:
    """Return (type, payload) or None for an unknown type. Raises ValidationError on bad payload."""
    try:
        job_type = JobType(envelope.type)
    except ValueError:
        return None
    return job_type, PAYLOADS[job_type].model_validate(envelope.payload)


__all__ = [
    "INGESTION_QUEUE",
    "PAYLOADS",
    "DocumentDeleteJob",
    "DocumentUpsertJob",
    "JobType",
    "SourceJob",
    "UserDriveJob",
    "job_envelope",
    "parse_job",
]
