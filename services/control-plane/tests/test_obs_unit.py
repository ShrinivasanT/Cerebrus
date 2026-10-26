"""obs.start/stop, retention purge and timestamp helpers (no database)."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI

from control_plane import obs
from control_plane.settings import ControlPlaneSettings


class FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self.rowcount = len(rows)

    def mappings(self) -> "FakeResult":
        return self

    def all(self) -> list[Any]:
        return self._rows

    def __iter__(self) -> Iterator[Any]:
        return iter(self._rows)


class FakeSession:
    """Answers each ``execute`` with the next queued row list and records (sql, params)."""

    def __init__(self, *results: list[Any]) -> None:
        self.queue = list(results)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> FakeResult:
        self.calls.append((str(stmt), dict(params or {})))
        return FakeResult(self.queue.pop(0) if self.queue else [])


class _Factory:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    def __call__(self) -> "_Factory":
        return self

    async def __aenter__(self) -> FakeSession:
        return self.session

    async def __aexit__(self, *exc: Any) -> None:
        return None


class _CommitSession(FakeSession):
    committed = False

    async def commit(self) -> None:
        self.committed = True


def test_to_utc() -> None:
    naive = datetime(2026, 1, 2, 3, 4, 5)
    assert obs.to_utc(naive) == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    plus2 = datetime(2026, 1, 2, 5, 0, tzinfo=timezone(timedelta(hours=2)))
    assert obs.to_utc(plus2) == datetime(2026, 1, 2, 3, 0, tzinfo=UTC)
    assert obs.to_utc(plus2).utcoffset() == timedelta(0)


async def test_start_without_url_leaves_engine_none_and_stop_is_safe(
    unit_settings: ControlPlaneSettings,
) -> None:
    app = FastAPI()
    app.state.session_factory = _Factory(_CommitSession())
    await obs.start(app, unit_settings)
    assert app.state.obs_engine is None
    assert app.state.obs_retention_task is not None
    await obs.stop(app)
    assert app.state.obs_retention_task is None
    await obs.stop(app)  # idempotent


async def test_start_with_url_creates_engine_and_stop_disposes_it(
    unit_settings: ControlPlaneSettings,
) -> None:
    settings = unit_settings.model_copy(
        update={"obs_database_url": "postgresql+asyncpg://u:p@127.0.0.1:1/litellm"}
    )
    app = FastAPI()
    app.state.session_factory = _Factory(_CommitSession())
    await obs.start(app, settings)
    assert app.state.obs_engine is not None
    assert app.state.obs_session_factory is not None
    await obs.stop(app)
    assert app.state.obs_engine is None


async def test_start_never_raises_on_bad_url(unit_settings: ControlPlaneSettings) -> None:
    settings = unit_settings.model_copy(update={"obs_database_url": "not a url"})
    app = FastAPI()
    app.state.session_factory = _Factory(_CommitSession())
    await obs.start(app, settings)
    assert app.state.obs_engine is None
    await obs.stop(app)


async def test_purge_binds_retention_days_and_commits() -> None:
    session = _CommitSession([object(), object()])
    removed = await obs.purge_expired_spans(_Factory(session), 14)  # type: ignore[arg-type]
    assert removed == 1 or removed == 2
    sql, params = session.calls[0]
    assert "DELETE FROM obs.trace_spans" in sql and ":days" in sql
    assert params == {"days": 14}
    assert session.committed


async def test_retention_loop_survives_errors(unit_settings: ControlPlaneSettings) -> None:
    class Boom:
        def __call__(self) -> "Boom":
            raise ConnectionError("db down")

    app = FastAPI()
    app.state.session_factory = Boom()
    await obs.start(app, unit_settings)
    await asyncio.sleep(0.05)
    task = app.state.obs_retention_task
    assert not task.done()  # the error was logged, not raised
    await obs.stop(app)
    assert task.done()
