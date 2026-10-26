import uuid

import pytest
from pydantic import ValidationError

from cb_common.jobs import (
    DocumentUpsertJob,
    JobType,
    SourceJob,
    job_envelope,
    parse_job,
)
from cb_common.queue import MessageEnvelope


def test_roundtrip() -> None:
    sid = uuid.uuid4()
    env = job_envelope(JobType.DOCUMENT_UPSERT, DocumentUpsertJob(source_id=sid, external_id="x"))
    parsed = parse_job(MessageEnvelope.model_validate_json(env.model_dump_json()))
    assert parsed is not None
    job_type, payload = parsed
    assert job_type is JobType.DOCUMENT_UPSERT
    assert isinstance(payload, DocumentUpsertJob)
    assert payload.source_id == sid


def test_wrong_payload_type_rejected() -> None:
    with pytest.raises(TypeError):
        job_envelope(JobType.DOCUMENT_UPSERT, SourceJob(source_id=uuid.uuid4()))


def test_unknown_type_is_none() -> None:
    assert parse_job(MessageEnvelope.new("nope", {})) is None


def test_bad_payload_raises() -> None:
    with pytest.raises(ValidationError):
        parse_job(MessageEnvelope.new(JobType.SOURCE_BACKFILL.value, {"source_id": "not-a-uuid"}))
