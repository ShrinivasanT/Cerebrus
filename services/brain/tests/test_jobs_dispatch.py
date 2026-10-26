"""Job routing: unknown and invalid messages are acked, unexpected errors propagate."""

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from brain_harness import RecordingSpans

from brain import jobs, pipeline, user_drives
from cb_common.jobs import (
    DocumentDeleteJob,
    DocumentUpsertJob,
    JobType,
    SourceJob,
    UserDriveJob,
    job_envelope,
)
from cb_common.logging import trace_id_var
from cb_common.queue import MessageEnvelope
from cb_common.spans import NullSpanRecorder
from cb_connectors import InvalidConnectorConfigError, UnknownConnectorError
from cb_connectors.google_drive import DriveAuthError, DriveCredentialsMissingError

SOURCE = uuid.uuid4()


@pytest.fixture
def handlers(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    mocks = {
        name: AsyncMock()
        for name in (
            "upsert_document",
            "delete_document",
            "backfill",
            "poll_changes",
            "reconcile",
            "reclassify",
            "sync_groups",
            "record_source_error",
        )
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(pipeline, name, mock)
    # No "User Drives" source unless a test seeds one.
    monkeypatch.setattr(user_drives, "user_drives_source", AsyncMock(return_value=None))
    monkeypatch.setattr(jobs, "_user_drives_source_id", [])
    return mocks


CTX: Any = MagicMock()
CTX.spans = NullSpanRecorder()


@pytest.mark.parametrize(
    ("job_type", "handler"),
    [
        (JobType.SOURCE_BACKFILL, "backfill"),
        (JobType.SOURCE_POLL_CHANGES, "poll_changes"),
        (JobType.SOURCE_RECONCILE, "reconcile"),
        (JobType.SOURCE_RECLASSIFY, "reclassify"),
        (JobType.SOURCE_SYNC_GROUPS, "sync_groups"),
    ],
)
async def test_source_jobs_route_to_their_handler(
    handlers: dict[str, AsyncMock], job_type: JobType, handler: str
) -> None:
    await jobs.handle_envelope(CTX, job_envelope(job_type, SourceJob(source_id=SOURCE)))
    handlers[handler].assert_awaited_once_with(CTX, SOURCE)
    others = [m for n, m in handlers.items() if n != handler]
    assert all(not m.await_count for m in others)


async def test_upsert_passes_the_ref_snapshot(handlers: dict[str, AsyncMock]) -> None:
    snapshot = {"source": "fake", "external_id": "a"}
    env = job_envelope(
        JobType.DOCUMENT_UPSERT,
        DocumentUpsertJob(source_id=SOURCE, external_id="a", ref=snapshot),
    )
    await jobs.handle_envelope(CTX, env)
    handlers["upsert_document"].assert_awaited_once_with(CTX, SOURCE, "a", snapshot)


async def test_delete_routes(handlers: dict[str, AsyncMock]) -> None:
    env = job_envelope(
        JobType.DOCUMENT_DELETE, DocumentDeleteJob(source_id=SOURCE, external_id="a")
    )
    await jobs.handle_envelope(CTX, env)
    handlers["delete_document"].assert_awaited_once_with(CTX, SOURCE, "a")


async def test_unknown_type_is_acked(handlers: dict[str, AsyncMock]) -> None:
    env = MessageEnvelope.new("source.teleport", {"source_id": str(SOURCE)})
    await jobs.handle_envelope(CTX, env)  # returns normally = ack
    assert not any(m.await_count for m in handlers.values())


async def test_invalid_payload_is_acked(handlers: dict[str, AsyncMock]) -> None:
    env = MessageEnvelope.new(JobType.SOURCE_BACKFILL.value, {"source_id": "not-a-uuid"})
    await jobs.handle_envelope(CTX, env)
    env = MessageEnvelope.new(JobType.SOURCE_BACKFILL.value, {"source_id": str(SOURCE), "x": 1})
    await jobs.handle_envelope(CTX, env)
    assert not any(m.await_count for m in handlers.values())


async def test_unexpected_error_propagates_and_is_recorded(
    handlers: dict[str, AsyncMock],
) -> None:
    handlers["backfill"].side_effect = ConnectionError("boom")
    env = job_envelope(JobType.SOURCE_BACKFILL, SourceJob(source_id=SOURCE))
    with pytest.raises(ConnectionError):
        await jobs.handle_envelope(CTX, env)
    handlers["record_source_error"].assert_awaited_once()
    assert handlers["record_source_error"].await_args.args[1] == SOURCE


@pytest.mark.parametrize(
    "error",
    [
        UnknownConnectorError("nope"),
        InvalidConnectorConfigError("bad config"),
        DriveCredentialsMissingError("drive.oauth_token_json is not set"),
        DriveAuthError("bad"),
    ],
)
async def test_misconfigured_source_is_acked_and_recorded(
    handlers: dict[str, AsyncMock], error: Exception
) -> None:
    handlers["poll_changes"].side_effect = error
    env = job_envelope(JobType.SOURCE_POLL_CHANGES, SourceJob(source_id=SOURCE))
    await jobs.handle_envelope(CTX, env)
    handlers["record_source_error"].assert_awaited_once()


async def test_make_handler_wraps_the_context(handlers: dict[str, AsyncMock]) -> None:
    handler = jobs.make_handler(CTX)
    await handler(job_envelope(JobType.SOURCE_RECLASSIFY, SourceJob(source_id=SOURCE)))
    handlers["reclassify"].assert_awaited_once_with(CTX, SOURCE)


async def test_job_runs_in_an_ingest_job_span_on_the_enqueuers_trace(
    handlers: dict[str, AsyncMock],
) -> None:
    seen: list[str | None] = []

    async def backfill(*_: object) -> None:
        seen.append(trace_id_var.get())

    handlers["backfill"].side_effect = backfill
    spans = RecordingSpans()
    ctx: Any = MagicMock()
    ctx.spans = spans
    env = job_envelope(JobType.SOURCE_BACKFILL, SourceJob(source_id=SOURCE))
    await jobs.handle_envelope(ctx, env)
    assert spans.spans == [
        ("ingest.job", {"job_type": "source.backfill", "source_id": str(SOURCE)}, None)
    ]
    assert seen == [env.trace_id]
    assert trace_id_var.get() is None  # restored afterwards


async def test_failed_job_span_is_marked_and_the_error_propagates(
    handlers: dict[str, AsyncMock],
) -> None:
    handlers["backfill"].side_effect = ConnectionError("boom")
    spans = RecordingSpans()
    ctx: Any = MagicMock()
    ctx.spans = spans
    with pytest.raises(ConnectionError):
        await jobs.handle_envelope(
            ctx, job_envelope(JobType.SOURCE_BACKFILL, SourceJob(source_id=SOURCE))
        )
    assert spans.spans[0][2] == "ConnectionError"


async def test_missing_drive_credentials_mark_the_span_with_the_code(
    handlers: dict[str, AsyncMock],
) -> None:
    handlers["poll_changes"].side_effect = DriveCredentialsMissingError("x")
    spans = RecordingSpans()
    ctx: Any = MagicMock()
    ctx.spans = spans
    await jobs.handle_envelope(
        ctx, job_envelope(JobType.SOURCE_POLL_CHANGES, SourceJob(source_id=SOURCE))
    )
    assert spans.spans[0][2] == "drive_credentials_missing"


# --- Phase 7: users' own Drives -------------------------------------------------------------


@pytest.mark.parametrize(
    ("job_type", "handler"),
    [
        (JobType.USER_DRIVE_BACKFILL, "backfill"),
        (JobType.USER_DRIVE_POLL, "poll"),
        (JobType.USER_DRIVE_RECONCILE, "reconcile"),
        (JobType.USER_DRIVE_DISCONNECT, "disconnect"),
    ],
)
async def test_user_drive_jobs_route_per_user(
    handlers: dict[str, AsyncMock], monkeypatch: pytest.MonkeyPatch, job_type: JobType, handler: str
) -> None:
    mock = AsyncMock()
    monkeypatch.setattr(user_drives, handler, mock)
    user = uuid.uuid4()
    await jobs.handle_envelope(CTX, job_envelope(job_type, UserDriveJob(user_id=user)))
    mock.assert_awaited_once_with(CTX, user)
    handlers["record_source_error"].assert_not_awaited()


async def test_upsert_with_a_fetcher_goes_to_user_drives(
    handlers: dict[str, AsyncMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    mock = AsyncMock()
    monkeypatch.setattr(user_drives, "upsert_document", mock)
    job = DocumentUpsertJob(source_id=SOURCE, external_id="f1", fetcher_user_id=uuid.uuid4())
    await jobs.handle_envelope(CTX, job_envelope(JobType.DOCUMENT_UPSERT, job))
    mock.assert_awaited_once()
    assert mock.await_args is not None and mock.await_args.args[1] == job
    handlers["upsert_document"].assert_not_awaited()


async def test_source_jobs_on_user_drives_fan_out_per_connected_user(
    handlers: dict[str, AsyncMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = MagicMock(id=SOURCE)
    monkeypatch.setattr(user_drives, "user_drives_source", AsyncMock(return_value=source))
    users = [uuid.uuid4(), uuid.uuid4()]
    monkeypatch.setattr(
        user_drives,
        "connected_users",
        AsyncMock(return_value=[MagicMock(user_id=u) for u in users]),
    )
    ctx: Any = MagicMock()
    ctx.spans = NullSpanRecorder()
    ctx.publisher.publish = AsyncMock()
    await jobs.handle_envelope(
        ctx, job_envelope(JobType.SOURCE_BACKFILL, SourceJob(source_id=SOURCE))
    )
    handlers["backfill"].assert_not_awaited()
    sent = [call.args[0] for call in ctx.publisher.publish.await_args_list]
    assert [e.type for e in sent] == [JobType.USER_DRIVE_BACKFILL.value] * 2
    assert [e.payload["user_id"] for e in sent] == [str(u) for u in users]
