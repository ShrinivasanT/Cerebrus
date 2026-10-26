"""Trace spans (Phase 6): ids, timings and small counts in obs.trace_spans. Frozen in wave 0.

Never text: no questions, answers, chunks, tool arguments or results, URLs or titles. Only the
attribute keys in ATTR_KEYS are written, as numbers, booleans or short codes (≤64 chars); the
table enforces scalars. Recording never fails the request: errors are swallowed and logged as
``span_write_failed`` with the exception class only.

The trace id is ``cb_common.logging.trace_id_var``; nesting uses ``current_span_id`` so a span
started inside another records it as parent.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, Protocol

SPAN_NAMES = frozenset(
    {
        "agent.message",  # root of a chat message (agent)
        "agent.callback",  # root of an Approve/Reject press (agent)
        "llm.plan",  # one planner round trip (agent)
        "llm.answer",  # answer generation (agent)
        "brain.search",  # agent → brain-api search (client) and brain-api handler (server)
        "brain.verify",  # citation verification
        "tool.read",
        "tool.write",
        "ingest.job",  # root of an ingestion job (brain worker)
        "ingest.document",
        "llm.embed",
        "llm.extract",
    }
)
ATTR_KEYS = frozenset(
    {
        "outcome",
        "cited",
        "result_count",
        "query_len",
        "rounds",
        "tools_used",
        "tool_slug",
        "toolkit",
        "decision",
        "job_type",
        "source_id",
        "chunks",
        "mime_type",
        "status_code",
        "error",  # short machine code, e.g. "timeout", "http_503"
        "route",
        "side",  # "client" | "server"
        "linked",
    }
)
MAX_ATTR_LEN = 64

current_span_id: ContextVar[str | None] = ContextVar("current_span_id", default=None)


def new_span_id() -> str:
    return uuid.uuid4().hex[:16]


def clean_attrs(attrs: dict[str, Any]) -> dict[str, Any]:
    """Keep only allowed keys with scalar values; strings truncated to MAX_ATTR_LEN."""
    out: dict[str, Any] = {}
    for key, value in attrs.items():
        if key not in ATTR_KEYS:
            continue
        if isinstance(value, uuid.UUID):
            value = str(value)
        if isinstance(value, str):
            out[key] = value[:MAX_ATTR_LEN]
        elif value is None or isinstance(value, bool | int | float):
            out[key] = value
    return out


class SpanHandle(Protocol):
    def set(self, **attrs: Any) -> None:
        """Add or overwrite attributes (filtered by clean_attrs)."""
        ...

    def fail(self, error: str) -> None:
        """Mark status=error with a short machine code (also set as the ``error`` attr)."""
        ...


class SpanRecorder(Protocol):
    def span(
        self, name: str, *, user_id: uuid.UUID | None = None, **attrs: Any
    ) -> Any:  # AbstractAsyncContextManager[SpanHandle]
        """``async with rec.span("brain.search", side="client") as s: ...``. An exception
        escaping the block marks the span error (code = exception class name) and re-raises."""
        ...


class _NullHandle:
    def set(self, **attrs: Any) -> None:
        return None

    def fail(self, error: str) -> None:
        return None


class NullSpanRecorder:
    """Records nothing; nesting still tracks span ids. Used in tests and when spans are off."""

    @asynccontextmanager
    async def span(
        self, name: str, *, user_id: uuid.UUID | None = None, **attrs: Any
    ) -> AsyncIterator[SpanHandle]:
        token = current_span_id.set(new_span_id())
        try:
            yield _NullHandle()
        finally:
            current_span_id.reset(token)


__all__ = [
    "ATTR_KEYS",
    "MAX_ATTR_LEN",
    "SPAN_NAMES",
    "NullSpanRecorder",
    "SpanHandle",
    "SpanRecorder",
    "clean_attrs",
    "current_span_id",
    "new_span_id",
]
