"""The caller's own usage per day (Phase 7): messages, tool calls, LLM calls, tokens and cost.

Messages and tool calls are counted from obs.trace_spans (``agent.message`` roots, ``tool.read``
and ``tool.write`` spans); LLM calls, tokens and cost come from cb_obs.spend_logs. Both are
filtered to the caller, taken from the token: there is no user parameter. Ingestion (embedding a
connected Drive) is shared work and stays in the admin's org view. Days are UTC. When the LLM
views are not configured the LLM columns read 0 and ``llm_available`` is False.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.logging import get_logger
from control_plane.deps import ActiveUser, SessionDep
from control_plane.obs import OptionalObsSessionDep
from control_plane.schemas.me import MyDailyUsage, MyUsageSummary

router = APIRouter(prefix="/me/usage", tags=["me"])
log = get_logger(__name__)

MAX_DAYS = 366

_SPANS = text(
    """
    SELECT (started_at AT TIME ZONE 'UTC')::date AS day,
           count(*) FILTER (WHERE span = 'agent.message' AND parent_id IS NULL) AS messages,
           count(*) FILTER (WHERE span IN ('tool.read', 'tool.write')) AS tool_calls
    FROM obs.trace_spans
    WHERE user_id = :user_id AND started_at >= :start AND started_at < :end_exclusive
    GROUP BY 1
    """
)
_LLM = text(
    """
    SELECT started_at::date AS day,
           count(*) AS llm_calls,
           COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
           COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
           COALESCE(SUM(spend), 0) AS cost
    FROM cb_obs.spend_logs
    WHERE user_id = :user_id AND started_at >= :start AND started_at < :end_exclusive
    GROUP BY 1
    """
)


def _today() -> date:
    return datetime.now(UTC).date()


def _bounds(start: date, end: date) -> dict[str, datetime]:
    """Aware bounds for obs.trace_spans; cb_obs is naive UTC, so ``_llm_rows`` drops tzinfo."""
    return {
        "start": datetime.combine(start, datetime.min.time(), UTC),
        "end_exclusive": datetime.combine(end + timedelta(days=1), datetime.min.time(), UTC),
    }


async def _llm_rows(
    obs: AsyncSession | None, user_id: uuid.UUID, start: date, end: date
) -> tuple[dict[date, Any], bool]:
    if obs is None:
        return {}, False
    bounds = {k: v.replace(tzinfo=None) for k, v in _bounds(start, end).items()}
    try:
        rows = (await obs.execute(_LLM, {"user_id": str(user_id), **bounds})).mappings().all()
    except SQLAlchemyError as exc:
        log.warning("my_usage_llm_query_failed", error=type(exc).__name__)
        return {}, False
    return {r["day"]: r for r in rows}, True


async def _daily(
    session: AsyncSession,
    obs: AsyncSession | None,
    user_id: uuid.UUID,
    start: date,
    end: date,
) -> tuple[list[MyDailyUsage], bool]:
    span_rows = (
        (await session.execute(_SPANS, {"user_id": user_id, **_bounds(start, end)}))
        .mappings()
        .all()
    )
    spans = {r["day"]: r for r in span_rows}
    llm, available = await _llm_rows(obs, user_id, start, end)
    out: list[MyDailyUsage] = []
    day = start
    while day <= end:
        s, c = spans.get(day), llm.get(day)
        out.append(
            MyDailyUsage(
                day=day,
                messages=int(s["messages"]) if s else 0,
                tool_calls=int(s["tool_calls"]) if s else 0,
                llm_calls=int(c["llm_calls"]) if c else 0,
                prompt_tokens=int(c["prompt_tokens"]) if c else 0,
                completion_tokens=int(c["completion_tokens"]) if c else 0,
                cost=float(c["cost"]) if c else 0.0,
            )
        )
        day += timedelta(days=1)
    return out, available


@router.get("/summary", response_model=MyUsageSummary)
async def my_usage_summary(
    user: ActiveUser,
    session: SessionDep,
    obs: OptionalObsSessionDep,
    days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = 30,
) -> MyUsageSummary:
    end = _today()
    rows, available = await _daily(session, obs, user.id, end - timedelta(days=days - 1), end)
    return MyUsageSummary(
        days=days,
        messages=sum(r.messages for r in rows),
        llm_calls=sum(r.llm_calls for r in rows),
        tool_calls=sum(r.tool_calls for r in rows),
        prompt_tokens=sum(r.prompt_tokens for r in rows),
        completion_tokens=sum(r.completion_tokens for r in rows),
        cost=round(sum(r.cost for r in rows), 6),
        llm_available=available,
    )


@router.get("/daily", response_model=list[MyDailyUsage])
async def my_usage_daily(
    user: ActiveUser,
    session: SessionDep,
    obs: OptionalObsSessionDep,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> list[MyDailyUsage]:
    """One row per day in ``from``..``to`` (inclusive UTC days, default the last 30), zeros
    included so the graph has no gaps."""
    end_day = end or _today()
    start_day = start or end_day - timedelta(days=29)
    if end_day < start_day:
        raise HTTPException(422, "to must not be before from")
    if (end_day - start_day).days + 1 > MAX_DAYS:
        raise HTTPException(422, f"range must not exceed {MAX_DAYS} days")
    rows, _ = await _daily(session, obs, user.id, start_day, end_day)
    return rows
