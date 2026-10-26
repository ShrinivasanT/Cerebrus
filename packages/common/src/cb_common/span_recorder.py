"""SQL-backed ``SpanRecorder`` (Phase 6, track S1).

Each span is written once, when it ends, in its own short transaction (``async with
session_factory()`` then commit), so a span never holds a request's transaction open. Only ids,
timings and the allowlisted scalar attributes are stored. Failures are swallowed and logged as
``span_write_failed`` with the exception class only.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.logging import get_logger, new_trace_id, trace_id_var
from cb_common.models.obs import TraceSpan
from cb_common.spans import (
    MAX_ATTR_LEN,
    SPAN_NAMES,
    SpanHandle,
    clean_attrs,
    current_span_id,
    new_span_id,
)

log = get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class _Handle:
    def __init__(self, attrs: dict[str, Any]) -> None:
        self.attrs = attrs
        self.status = "ok"

    def set(self, **attrs: Any) -> None:
        self.attrs.update(clean_attrs(attrs))

    def fail(self, error: str) -> None:
        self.status = "error"
        self.attrs["error"] = error[:MAX_ATTR_LEN]


class SqlSpanRecorder:
    def __init__(self, session_factory: SessionFactory, service: str) -> None:
        self._session_factory = session_factory
        self._service = service

    @asynccontextmanager
    async def span(
        self, name: str, *, user_id: uuid.UUID | None = None, **attrs: Any
    ) -> AsyncIterator[SpanHandle]:
        trace_token = None
        trace_id = trace_id_var.get()
        if not trace_id:
            trace_id = new_trace_id()
            trace_token = trace_id_var.set(trace_id)
        parent_id = current_span_id.get()
        span_id = new_span_id()
        span_token = current_span_id.set(span_id)
        handle = _Handle(clean_attrs(attrs))
        started_at = datetime.now(UTC)
        t0 = time.perf_counter()
        try:
            yield handle
        except BaseException as exc:
            if handle.status != "error":
                handle.fail(type(exc).__name__)
            raise
        finally:
            duration_ms = (time.perf_counter() - t0) * 1000.0
            current_span_id.reset(span_token)
            try:
                if name in SPAN_NAMES:
                    await self._write(
                        trace_id=trace_id,
                        span_id=span_id,
                        parent_id=parent_id,
                        name=name,
                        started_at=started_at,
                        duration_ms=duration_ms,
                        handle=handle,
                        user_id=user_id,
                    )
                else:
                    log.warning("span_name_unknown", span=name[:64])
            finally:
                if trace_token is not None:
                    trace_id_var.reset(trace_token)

    async def _write(
        self,
        *,
        trace_id: str,
        span_id: str,
        parent_id: str | None,
        name: str,
        started_at: datetime,
        duration_ms: float,
        handle: _Handle,
        user_id: uuid.UUID | None,
    ) -> None:
        # The id is generated here: the table role may INSERT but not SELECT, so the insert must
        # not RETURNING a server default.
        stmt = insert(TraceSpan).values(
            id=uuid.uuid4(),
            trace_id=trace_id[:128],
            span_id=span_id,
            parent_id=parent_id,
            span=name,
            service=self._service,
            started_at=started_at,
            duration_ms=duration_ms,
            status=handle.status,
            user_id=user_id,
            attrs=handle.attrs,
        )
        try:
            async with self._session_factory() as session:
                await session.execute(stmt)
                await session.commit()
        except Exception as exc:
            log.warning("span_write_failed", span=name, error_type=type(exc).__name__)


__all__ = ["SessionFactory", "SqlSpanRecorder"]
