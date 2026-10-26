"""SQLAlchemy models for the `obs` schema (control migration 0005). Never text: see
cb_common.spans."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Index, Text
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cb_common.models.base import ObsBase


class TraceSpan(ObsBase):
    __tablename__ = "trace_spans"
    __table_args__ = (
        Index("ix_trace_spans_trace_id", "trace_id"),
        Index("ix_trace_spans_started_at", "started_at"),
        Index("ix_trace_spans_span", "span", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sql_text("gen_random_uuid()")
    )
    trace_id: Mapped[str] = mapped_column(Text)
    span_id: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[str | None] = mapped_column(Text)
    span: Mapped[str] = mapped_column(Text)
    service: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime]
    duration_ms: Mapped[float]
    status: Mapped[str] = mapped_column(Text)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    attrs: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql_text("'{}'"))


__all__ = ["TraceSpan"]
