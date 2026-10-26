"""Trace schemas: spans from obs.trace_spans plus LLM calls from cb_obs.spend_logs."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class TraceSummary(BaseModel):
    trace_id: str
    root_span: str
    service: str
    started_at: datetime
    duration_ms: float
    status: str
    user_id: uuid.UUID | None
    user_email: str | None
    outcome: str | None
    span_count: int


class TracePage(BaseModel):
    items: list[TraceSummary]
    limit: int
    offset: int


class SpanOut(BaseModel):
    span_id: str
    parent_id: str | None
    span: str
    service: str
    started_at: datetime
    duration_ms: float
    status: str
    user_id: uuid.UUID | None
    attrs: dict[str, Any]


class LlmCall(BaseModel):
    request_id: str
    key_alias: str | None
    model_group: str | None
    model: str | None
    started_at: datetime
    duration_ms: float | None
    prompt_tokens: int
    completion_tokens: int
    spend: float
    status: str | None


class TraceOut(BaseModel):
    trace_id: str
    spans: list[SpanOut]
    llm_calls: list[LlmCall]
