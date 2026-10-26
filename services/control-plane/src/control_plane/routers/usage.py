"""Admin LLM usage and cost from the cb_obs views in the litellm database (track CO).

Read-only; nothing here is audited. Date ranges are inclusive UTC days (max 366). cb_obs
timestamps are naive UTC; the budget reset time is returned timezone-aware.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.logging import get_logger
from cb_common.models import User
from control_plane.deps import SessionDep, require_admin
from control_plane.obs import ObsSessionDep, to_utc
from control_plane.schemas.usage import (
    DailyUsage,
    KeyBudget,
    ModelSpend,
    ServiceSpend,
    UsageSummary,
    UserUsage,
)

router = APIRouter(
    prefix="/admin/usage", tags=["admin: usage"], dependencies=[Depends(require_admin)]
)
log = get_logger(__name__)

MAX_DAYS = 366
_UUID_RE = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"

_TOTALS = text(
    """
    SELECT COALESCE(SUM(spend), 0) AS spend,
           COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
           COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
           COALESCE(SUM(api_requests), 0) AS requests,
           COALESCE(SUM(failed_requests), 0) AS failed
    FROM cb_obs.daily_spend
    WHERE day >= :start AND day <= :end
    """
)
_BY_SERVICE = text(
    """
    SELECT COALESCE(key_alias, 'unknown') AS key_alias,
           COALESCE(SUM(spend), 0) AS spend,
           COALESCE(SUM(api_requests), 0) AS requests
    FROM cb_obs.daily_spend
    WHERE day >= :start AND day <= :end
    GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 100
    """
)
_BY_MODEL = text(
    """
    SELECT COALESCE(model_group, 'unknown') AS model_group,
           COALESCE(SUM(spend), 0) AS spend,
           COALESCE(SUM(api_requests), 0) AS requests
    FROM cb_obs.daily_spend
    WHERE day >= :start AND day <= :end
    GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 100
    """
)
_DAILY_TEMPLATE = """
    SELECT day,
           COALESCE({column}, 'unknown') AS grp,
           COALESCE(SUM(spend), 0) AS spend,
           COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
           COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
           COALESCE(SUM(api_requests), 0) AS requests,
           COALESCE(SUM(failed_requests), 0) AS failed
    FROM cb_obs.daily_spend
    WHERE day >= :start AND day <= :end
    GROUP BY day, 2 ORDER BY day, 2
"""
# `column` is picked from this fixed map, never from request input.
_DAILY = {
    "service": text(_DAILY_TEMPLATE.format(column="key_alias")),
    "model": text(_DAILY_TEMPLATE.format(column="model_group")),
}
_USERS = text(
    """
    SELECT user_id,
           COALESCE(SUM(spend), 0) AS spend,
           COUNT(*) AS requests,
           COALESCE(SUM(total_tokens), 0) AS tokens
    FROM cb_obs.spend_logs
    WHERE started_at >= :start AND started_at < :end_exclusive AND user_id ~ :uuid_re
    GROUP BY user_id ORDER BY 2 DESC, 1 LIMIT :limit
    """
)
_BUDGETS = text(
    """
    SELECT key_alias, COALESCE(spend, 0) AS spend, max_budget, budget_duration, budget_reset_at
    FROM cb_obs.key_budgets ORDER BY key_alias
    """
)


def _today() -> date:
    return datetime.now(UTC).date()


def _check_range(start: date, end: date) -> None:
    if end < start:
        raise HTTPException(422, "end must not be before start")
    if (end - start).days + 1 > MAX_DAYS:
        raise HTTPException(422, f"range must not exceed {MAX_DAYS} days")


def _resolve_range(start: date | None, end: date | None) -> tuple[date, date]:
    """Inclusive UTC days. Defaults: end = today, start = 29 days earlier."""
    end_day = end or _today()
    start_day = start or end_day - timedelta(days=29)
    _check_range(start_day, end_day)
    return start_day, end_day


async def _rows(session: AsyncSession, stmt: Any, params: dict[str, Any]) -> list[Any]:
    try:
        return list((await session.execute(stmt, params)).mappings().all())
    except SQLAlchemyError as exc:
        log.warning("usage_query_failed", error=type(exc).__name__)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "usage data is unavailable"
        ) from None


@router.get("/summary", response_model=UsageSummary)
async def usage_summary(
    obs: ObsSessionDep, days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = 30
) -> UsageSummary:
    end = _today()
    params = {"start": end - timedelta(days=days - 1), "end": end}
    totals = (await _rows(obs, _TOTALS, params))[0]
    by_service = await _rows(obs, _BY_SERVICE, params)
    by_model = await _rows(obs, _BY_MODEL, params)
    return UsageSummary(
        days=days,
        spend=float(totals["spend"]),
        prompt_tokens=int(totals["prompt_tokens"]),
        completion_tokens=int(totals["completion_tokens"]),
        requests=int(totals["requests"]),
        failed=int(totals["failed"]),
        by_service=[
            ServiceSpend(
                key_alias=r["key_alias"], spend=float(r["spend"]), requests=int(r["requests"])
            )
            for r in by_service
        ],
        by_model=[
            ModelSpend(
                model_group=r["model_group"], spend=float(r["spend"]), requests=int(r["requests"])
            )
            for r in by_model
        ],
    )


@router.get("/daily", response_model=list[DailyUsage])
async def usage_daily(
    obs: ObsSessionDep,
    start: date | None = None,
    end: date | None = None,
    group_by: Literal["service", "model"] = "service",
) -> list[DailyUsage]:
    start_day, end_day = _resolve_range(start, end)
    rows = await _rows(obs, _DAILY[group_by], {"start": start_day, "end": end_day})
    return [
        DailyUsage(
            day=r["day"],
            group=r["grp"],
            spend=float(r["spend"]),
            prompt_tokens=int(r["prompt_tokens"]),
            completion_tokens=int(r["completion_tokens"]),
            requests=int(r["requests"]),
            failed=int(r["failed"]),
        )
        for r in rows
    ]


@router.get("/users", response_model=list[UserUsage])
async def usage_users(
    obs: ObsSessionDep,
    session: SessionDep,
    start: date | None = None,
    end: date | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[UserUsage]:
    start_day, end_day = _resolve_range(start, end)
    rows = await _rows(
        obs,
        _USERS,
        {
            "start": datetime.combine(start_day, datetime.min.time()),
            "end_exclusive": datetime.combine(end_day + timedelta(days=1), datetime.min.time()),
            "uuid_re": _UUID_RE,
            "limit": limit,
        },
    )
    ids = [uuid.UUID(str(r["user_id"])) for r in rows]
    emails: dict[uuid.UUID, str] = {}
    if ids:
        found = await session.execute(select(User.id, User.email).where(User.id.in_(ids)))
        emails = {row.id: row.email for row in found}
    return [
        UserUsage(
            user_id=uid,
            email=emails.get(uid),
            spend=float(r["spend"]),
            requests=int(r["requests"]),
            tokens=int(r["tokens"]),
        )
        for uid, r in zip(ids, rows, strict=True)
    ]


@router.get("/budgets", response_model=list[KeyBudget])
async def usage_budgets(obs: ObsSessionDep) -> list[KeyBudget]:
    rows = await _rows(obs, _BUDGETS, {})
    return [
        KeyBudget(
            key_alias=r["key_alias"],
            spend=float(r["spend"]),
            max_budget=None if r["max_budget"] is None else float(r["max_budget"]),
            budget_duration=r["budget_duration"],
            budget_reset_at=None if r["budget_reset_at"] is None else to_utc(r["budget_reset_at"]),
        )
        for r in rows
    ]
