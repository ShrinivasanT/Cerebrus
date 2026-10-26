"""Usage endpoints against fake sessions (SQL shape, params, response mapping)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from control_plane.deps import get_session, require_admin
from control_plane.main import create_app
from control_plane.obs import get_obs_session, get_optional_obs_session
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


def build_app(
    settings: ControlPlaneSettings,
    *,
    main: FakeSession | None = None,
    obs: FakeSession | None = None,
) -> FastAPI:
    """App with admin auth bypassed and fake sessions. ``obs=None`` leaves the obs engine
    unconfigured (the lifespan is not run), so usage answers 503."""
    app = create_app(settings)
    app.dependency_overrides[require_admin] = lambda: None
    app.dependency_overrides[get_session] = lambda: main or FakeSession()
    if obs is not None:
        app.dependency_overrides[get_obs_session] = lambda: obs
        app.dependency_overrides[get_optional_obs_session] = lambda: obs
    return app


def _client(app) -> httpx.AsyncClient:  # type: ignore[no-untyped-def]
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_503_when_obs_not_configured(unit_settings: ControlPlaneSettings) -> None:
    app = build_app(unit_settings)
    async with _client(app) as c:
        for path in ("summary", "daily", "users", "budgets"):
            resp = await c.get(f"/admin/usage/{path}")
            assert resp.status_code == 503, path
            assert resp.json() == {"detail": "usage data is not configured"}


async def test_summary(unit_settings: ControlPlaneSettings) -> None:
    obs = FakeSession(
        [{"spend": 1.5, "prompt_tokens": 10, "completion_tokens": 5, "requests": 3, "failed": 1}],
        [{"key_alias": "agent", "spend": 1.0, "requests": 2}],
        [{"model_group": "chat", "spend": 1.5, "requests": 3}],
    )
    app = build_app(unit_settings, obs=obs)
    async with _client(app) as c:
        resp = await c.get("/admin/usage/summary", params={"days": 7})
    assert resp.status_code == 200
    assert resp.json() == {
        "days": 7,
        "spend": 1.5,
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "requests": 3,
        "failed": 1,
        "by_service": [{"key_alias": "agent", "spend": 1.0, "requests": 2}],
        "by_model": [{"model_group": "chat", "spend": 1.5, "requests": 3}],
    }
    params = obs.calls[0][1]
    assert (params["end"] - params["start"]).days == 6
    assert ":start" in obs.calls[0][0]


@pytest.mark.parametrize("days", [0, 367])
async def test_summary_days_validated(unit_settings: ControlPlaneSettings, days: int) -> None:
    app = build_app(unit_settings, obs=FakeSession())
    async with _client(app) as c:
        assert (await c.get("/admin/usage/summary", params={"days": days})).status_code == 422


async def test_daily_group_by_and_mapping(unit_settings: ControlPlaneSettings) -> None:
    row = {
        "day": date(2026, 3, 1),
        "grp": "gpt",
        "spend": 0.25,
        "prompt_tokens": 4,
        "completion_tokens": 2,
        "requests": 1,
        "failed": 0,
    }
    obs = FakeSession([row], [row])
    app = build_app(unit_settings, obs=obs)
    async with _client(app) as c:
        resp = await c.get(
            "/admin/usage/daily",
            params={"start": "2026-03-01", "end": "2026-03-02", "group_by": "model"},
        )
        await c.get("/admin/usage/daily", params={"start": "2026-03-01", "end": "2026-03-02"})
    assert resp.json() == [
        {
            "day": "2026-03-01",
            "group": "gpt",
            "spend": 0.25,
            "prompt_tokens": 4,
            "completion_tokens": 2,
            "requests": 1,
            "failed": 0,
        }
    ]
    assert "model_group" in obs.calls[0][0] and "key_alias" not in obs.calls[0][0]
    assert "key_alias" in obs.calls[1][0]
    assert obs.calls[0][1] == {"start": date(2026, 3, 1), "end": date(2026, 3, 2)}


async def test_daily_range_validation(unit_settings: ControlPlaneSettings) -> None:
    app = build_app(unit_settings, obs=FakeSession())
    async with _client(app) as c:
        too_long = await c.get(
            "/admin/usage/daily", params={"start": "2025-01-01", "end": "2026-01-02"}
        )
        backwards = await c.get(
            "/admin/usage/daily", params={"start": "2026-03-02", "end": "2026-03-01"}
        )
        bad_group = await c.get("/admin/usage/daily", params={"group_by": "user"})
        ok = await c.get("/admin/usage/daily", params={"start": "2025-01-01", "end": "2025-12-31"})
    assert too_long.status_code == 422
    assert backwards.status_code == 422
    assert bad_group.status_code == 422
    assert ok.status_code == 200  # 365 days


async def test_users_email_lookup_second_query(unit_settings: ControlPlaneSettings) -> None:
    known, unknown = uuid.uuid4(), uuid.uuid4()
    obs = FakeSession(
        [
            {"user_id": str(known), "spend": 2.0, "requests": 5, "tokens": 100},
            {"user_id": str(unknown), "spend": 1.0, "requests": 1, "tokens": 7},
        ]
    )
    main = FakeSession([SimpleNamespace(id=known, email="a@corp.test")])
    app = build_app(unit_settings, main=main, obs=obs)
    async with _client(app) as c:
        resp = await c.get(
            "/admin/usage/users", params={"start": "2026-03-01", "end": "2026-03-01", "limit": 10}
        )
    assert resp.json() == [
        {"user_id": str(known), "email": "a@corp.test", "spend": 2.0, "requests": 5, "tokens": 100},
        {"user_id": str(unknown), "email": None, "spend": 1.0, "requests": 1, "tokens": 7},
    ]
    params = obs.calls[0][1]
    assert params["start"] == datetime(2026, 3, 1)
    assert params["end_exclusive"] == datetime(2026, 3, 2)
    assert params["limit"] == 10
    assert len(main.calls) == 1


async def test_users_empty_skips_email_query(unit_settings: ControlPlaneSettings) -> None:
    main = FakeSession()
    app = build_app(unit_settings, main=main, obs=FakeSession([]))
    async with _client(app) as c:
        resp = await c.get("/admin/usage/users")
    assert resp.json() == [] and main.calls == []


async def test_budgets_timestamps_are_aware(unit_settings: ControlPlaneSettings) -> None:
    obs = FakeSession(
        [
            {
                "key_alias": "agent",
                "spend": 3.0,
                "max_budget": 10,
                "budget_duration": "30d",
                "budget_reset_at": datetime(2026, 4, 1, 0, 0),
            },
            {
                "key_alias": "brain",
                "spend": 0,
                "max_budget": None,
                "budget_duration": None,
                "budget_reset_at": None,
            },
        ]
    )
    app = build_app(unit_settings, obs=obs)
    async with _client(app) as c:
        body = (await c.get("/admin/usage/budgets")).json()
    reset = datetime.fromisoformat(body[0]["budget_reset_at"])
    assert reset == datetime(2026, 4, 1, tzinfo=UTC) and reset.utcoffset() == timedelta(0)
    assert body[0]["max_budget"] == 10.0
    assert body[1]["max_budget"] is None and body[1]["budget_reset_at"] is None
