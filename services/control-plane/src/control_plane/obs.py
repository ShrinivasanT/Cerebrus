"""Observability data access (track CO): the litellm cb_obs views and obs.trace_spans.

``start``/``stop`` are wired into the app lifespan. ``start`` opens a second async engine on
``settings.obs_database_url`` (None = usage views answer 503) and starts the hourly span-retention
task on the main engine. Neither function ever raises.

cb_obs timestamps are ``timestamp without time zone`` in UTC; ``to_utc`` makes them aware.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cb_common.db import create_engine, create_session_factory
from cb_common.logging import get_logger
from control_plane.settings import ControlPlaneSettings

log = get_logger(__name__)

RETENTION_INTERVAL_SECONDS = 3600
NOT_CONFIGURED = "usage data is not configured"

_PURGE_SQL = text(
    "DELETE FROM obs.trace_spans WHERE started_at < now() - make_interval(days => :days)"
)


def to_utc(value: datetime) -> datetime:
    """Naive datetimes (cb_obs) are UTC; aware ones are converted to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def purge_expired_spans(session_factory: async_sessionmaker[AsyncSession], days: int) -> int:
    """Delete spans older than ``days`` days; returns the number of rows removed."""
    async with session_factory() as session:
        result = await session.execute(_PURGE_SQL, {"days": days})
        await session.commit()
        return int(getattr(result, "rowcount", 0) or 0)


async def _retention_loop(app: FastAPI, days: int) -> None:
    while True:
        try:
            removed = await purge_expired_spans(app.state.session_factory, days)
            log.info("trace_spans_purged", removed=removed, retention_days=days)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never let the loop die; log the class only
            log.warning("trace_spans_purge_failed", error=type(exc).__name__)
        await asyncio.sleep(RETENTION_INTERVAL_SECONDS)


async def start(app: FastAPI, settings: ControlPlaneSettings) -> None:
    """Called once after the main engine exists. Must not raise (log and continue)."""
    app.state.obs_engine = None
    app.state.obs_session_factory = None
    app.state.obs_retention_task = None
    try:
        if settings.obs_database_url:
            engine = create_engine(settings.obs_database_url, pool_size=3, max_overflow=2)
            app.state.obs_engine = engine
            app.state.obs_session_factory = create_session_factory(engine)
        else:
            log.info("obs_not_configured")
    except Exception as exc:
        log.warning("obs_engine_failed", error=type(exc).__name__)
    try:
        days = max(1, settings.obs_span_retention_days)
        app.state.obs_retention_task = asyncio.create_task(
            _retention_loop(app, days), name="trace-span-retention"
        )
    except Exception as exc:
        log.warning("obs_retention_failed", error=type(exc).__name__)


async def stop(app: FastAPI) -> None:
    """Cancel background tasks and dispose the obs engine. Must not raise."""
    task: asyncio.Task[None] | None = getattr(app.state, "obs_retention_task", None)
    app.state.obs_retention_task = None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    engine = getattr(app.state, "obs_engine", None)
    app.state.obs_engine = None
    app.state.obs_session_factory = None
    if engine is not None:
        try:
            await engine.dispose()
        except Exception as exc:
            log.warning("obs_dispose_failed", error=type(exc).__name__)


async def get_obs_session(request: Request) -> AsyncIterator[AsyncSession]:
    """A read-only session on the litellm database, or 503 when it is not configured."""
    factory: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state, "obs_session_factory", None
    )
    if factory is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_CONFIGURED)
    async with factory() as session:
        yield session


async def get_optional_obs_session(request: Request) -> AsyncIterator[AsyncSession | None]:
    """Like ``get_obs_session`` but yields None when the obs engine is not configured."""
    factory: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state, "obs_session_factory", None
    )
    if factory is None:
        yield None
        return
    async with factory() as session:
        yield session


ObsSessionDep = Annotated[AsyncSession, Depends(get_obs_session)]
OptionalObsSessionDep = Annotated[AsyncSession | None, Depends(get_optional_obs_session)]

__all__ = [
    "NOT_CONFIGURED",
    "ObsSessionDep",
    "OptionalObsSessionDep",
    "get_obs_session",
    "get_optional_obs_session",
    "purge_expired_spans",
    "start",
    "stop",
    "to_utc",
]
