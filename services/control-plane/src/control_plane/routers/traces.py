"""Admin trace views over obs.trace_spans plus LLM calls (track CO).

Spans live in the control database (obs.trace_spans); LLM calls come from cb_obs.spend_logs and
are empty when the obs engine is not configured. Read-only; nothing here is audited.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.logging import get_logger
from control_plane.deps import SessionDep, require_admin
from control_plane.obs import OptionalObsSessionDep, to_utc
from control_plane.schemas.traces import LlmCall, SpanOut, TraceOut, TracePage, TraceSummary

router = APIRouter(
    prefix="/admin/traces", tags=["admin: traces"], dependencies=[Depends(require_admin)]
)
log = get_logger(__name__)

MAX_LLM_CALLS = 500
MAX_SPANS = 2000

_LIST_HEAD = """
    SELECT r.trace_id, r.span AS root_span, r.service, r.started_at, r.duration_ms, r.status,
           r.user_id, u.email AS user_email, r.attrs ->> 'outcome' AS outcome,
           (SELECT count(*) FROM obs.trace_spans c WHERE c.trace_id = r.trace_id) AS span_count
    FROM obs.trace_spans r
    LEFT JOIN control.users u ON u.id = r.user_id
    WHERE r.parent_id IS NULL
"""
_LIST_TAIL = " ORDER BY r.started_at DESC, r.id DESC LIMIT :limit OFFSET :offset"
_SPANS = text(
    """
    SELECT span_id, parent_id, span, service, started_at, duration_ms, status, user_id, attrs
    FROM obs.trace_spans WHERE trace_id = :trace_id
    ORDER BY started_at, id LIMIT :limit
    """
)
_LLM_CALLS = text(
    """
    SELECT request_id, key_alias, model_group, model, started_at,
           COALESCE(request_duration_ms::double precision,
                    EXTRACT(EPOCH FROM (ended_at - started_at)) * 1000) AS duration_ms,
           COALESCE(prompt_tokens, 0) AS prompt_tokens,
           COALESCE(completion_tokens, 0) AS completion_tokens,
           COALESCE(spend, 0) AS spend, status
    FROM cb_obs.spend_logs WHERE trace_id = :trace_id
    ORDER BY started_at, request_id LIMIT :limit
    """
)


_OWNED = text(
    """
    SELECT EXISTS (
        SELECT 1 FROM obs.trace_spans
        WHERE trace_id = :trace_id AND parent_id IS NULL AND user_id = :owner
    )
    """
)


def _aware(value: datetime | None) -> datetime | None:
    return None if value is None else to_utc(value)


async def trace_page(
    session: AsyncSession,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    root: str | None = None,
    user_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> TracePage:
    """Root spans, newest first. Shared with /me/traces, which always passes the caller."""
    conditions: list[str] = []
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if since is not None:
        conditions.append("r.started_at >= :since")
        params["since"] = to_utc(since)
    if until is not None:
        conditions.append("r.started_at <= :until")
        params["until"] = to_utc(until)
    if root is not None:
        conditions.append("r.span = :root")
        params["root"] = root
    if user_id is not None:
        conditions.append("r.user_id = :user_id")
        params["user_id"] = user_id
    if status_filter is not None:
        conditions.append("r.status = :status")
        params["status"] = status_filter
    # Only fixed fragments are concatenated; every value is a bind parameter.
    sql = _LIST_HEAD + "".join(f" AND {c}" for c in conditions) + _LIST_TAIL
    rows = (await session.execute(text(sql), params)).mappings().all()
    return TracePage(
        items=[
            TraceSummary(
                trace_id=r["trace_id"],
                root_span=r["root_span"],
                service=r["service"],
                started_at=to_utc(r["started_at"]),
                duration_ms=float(r["duration_ms"]),
                status=r["status"],
                user_id=r["user_id"],
                user_email=r["user_email"],
                outcome=r["outcome"],
                span_count=int(r["span_count"]),
            )
            for r in rows
        ],
        limit=limit,
        offset=offset,
    )


async def load_trace(
    session: AsyncSession,
    obs: AsyncSession | None,
    trace_id: str,
    *,
    owner: uuid.UUID | None = None,
) -> TraceOut:
    """All spans and LLM calls of one trace; 404 when it does not exist. With ``owner`` (the
    /me view) a trace whose root span belongs to anyone else is a 404 too, never a 403."""
    if owner is not None:
        found = await session.scalar(_OWNED, {"trace_id": trace_id, "owner": owner})
        if not found:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "trace not found")
    span_rows = (
        (await session.execute(_SPANS, {"trace_id": trace_id, "limit": MAX_SPANS})).mappings().all()
    )
    if not span_rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "trace not found")
    calls: list[LlmCall] = []
    if obs is not None:
        try:
            call_rows = (
                (await obs.execute(_LLM_CALLS, {"trace_id": trace_id, "limit": MAX_LLM_CALLS}))
                .mappings()
                .all()
            )
        except SQLAlchemyError as exc:
            log.warning("llm_calls_query_failed", error=type(exc).__name__)
            call_rows = []
        calls = [
            LlmCall(
                request_id=str(r["request_id"]),
                key_alias=r["key_alias"],
                model_group=r["model_group"],
                model=r["model"],
                started_at=to_utc(r["started_at"]),
                duration_ms=None if r["duration_ms"] is None else float(r["duration_ms"]),
                prompt_tokens=int(r["prompt_tokens"]),
                completion_tokens=int(r["completion_tokens"]),
                spend=float(r["spend"]),
                status=r["status"],
            )
            for r in call_rows
        ]
    return TraceOut(
        trace_id=trace_id,
        spans=[
            SpanOut(
                span_id=r["span_id"],
                parent_id=r["parent_id"],
                span=r["span"],
                service=r["service"],
                started_at=to_utc(r["started_at"]),
                duration_ms=float(r["duration_ms"]),
                status=r["status"],
                user_id=r["user_id"],
                attrs=dict(r["attrs"] or {}),
            )
            for r in span_rows
        ],
        llm_calls=calls,
    )


@router.get("", response_model=TracePage)
async def list_traces(
    session: SessionDep,
    since: datetime | None = None,
    until: datetime | None = None,
    root: Literal["agent.message", "agent.callback", "ingest.job"] | None = None,
    user_id: uuid.UUID | None = None,
    status_filter: Annotated[Literal["ok", "error"] | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TracePage:
    return await trace_page(
        session,
        since=since,
        until=until,
        root=root,
        user_id=user_id,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@router.get("/{trace_id}", response_model=TraceOut)
async def get_trace(
    session: SessionDep,
    obs: OptionalObsSessionDep,
    trace_id: Annotated[str, Path(min_length=1, max_length=128)],
) -> TraceOut:
    return await load_trace(session, obs, trace_id)
