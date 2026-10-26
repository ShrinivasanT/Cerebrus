"""Trace endpoints against fake sessions."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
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


def _root(user_id: uuid.UUID | None = None) -> dict[str, object]:
    return {
        "trace_id": "t1",
        "root_span": "agent.message",
        "service": "agent",
        "started_at": datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
        "duration_ms": 120.5,
        "status": "ok",
        "user_id": user_id,
        "user_email": "a@corp.test" if user_id else None,
        "outcome": "answered",
        "span_count": 4,
    }


async def test_list_maps_rows_and_defaults(unit_settings: ControlPlaneSettings) -> None:
    uid = uuid.uuid4()
    main = FakeSession([_root(uid)])
    app = build_app(unit_settings, main=main)
    async with _client(app) as c:
        resp = await c.get("/admin/traces")
    body = resp.json()
    assert body["limit"] == 50 and body["offset"] == 0
    item = body["items"][0]
    assert item["trace_id"] == "t1" and item["span_count"] == 4 and item["outcome"] == "answered"
    assert item["user_id"] == str(uid) and item["user_email"] == "a@corp.test"
    assert item["started_at"].endswith("Z") or item["started_at"].endswith("+00:00")
    sql, params = main.calls[0]
    assert "parent_id IS NULL" in sql
    assert params == {"limit": 50, "offset": 0}


async def test_list_filters_are_bound_not_interpolated(
    unit_settings: ControlPlaneSettings,
) -> None:
    uid = uuid.uuid4()
    main = FakeSession([])
    app = build_app(unit_settings, main=main)
    async with _client(app) as c:
        resp = await c.get(
            "/admin/traces",
            params={
                "since": "2026-03-01T00:00:00",
                "until": "2026-03-02T00:00:00+02:00",
                "root": "ingest.job",
                "user_id": str(uid),
                "status": "error",
                "limit": 10,
                "offset": 20,
            },
        )
    assert resp.status_code == 200
    sql, params = main.calls[0]
    for fragment in ("r.started_at >= :since", "r.started_at <= :until", "r.span = :root"):
        assert fragment in sql
    assert "r.user_id = :user_id" in sql and "r.status = :status" in sql
    assert "ingest.job" not in sql and str(uid) not in sql
    assert params["since"] == datetime(2026, 3, 1, tzinfo=UTC)
    assert params["until"] == datetime(2026, 3, 1, 22, 0, tzinfo=UTC)
    assert params["root"] == "ingest.job" and params["user_id"] == uid
    assert params["status"] == "error" and params["limit"] == 10 and params["offset"] == 20


async def test_list_rejects_bad_params(unit_settings: ControlPlaneSettings) -> None:
    app = build_app(unit_settings, main=FakeSession())
    async with _client(app) as c:
        for params in (
            {"root": "tool.read"},
            {"status": "weird"},
            {"limit": 0},
            {"limit": 201},
            {"offset": -1},
            {"user_id": "nope"},
        ):
            assert (await c.get("/admin/traces", params=params)).status_code == 422, params


def _span(span_id: str, parent: str | None, name: str) -> dict[str, object]:
    return {
        "span_id": span_id,
        "parent_id": parent,
        "span": name,
        "service": "agent",
        "started_at": datetime(2026, 3, 1, 12, 0, tzinfo=UTC),
        "duration_ms": 10.0,
        "status": "ok",
        "user_id": None,
        "attrs": {"outcome": "answered", "cited": True},
    }


async def test_detail_404(unit_settings: ControlPlaneSettings) -> None:
    app = build_app(unit_settings, main=FakeSession([]), obs=FakeSession())
    async with _client(app) as c:
        assert (await c.get("/admin/traces/missing")).status_code == 404


async def test_detail_with_llm_calls(unit_settings: ControlPlaneSettings) -> None:
    main = FakeSession([_span("a", None, "agent.message"), _span("b", "a", "llm.answer")])
    started = datetime(2026, 3, 1, 12, 0, 1)  # naive UTC from cb_obs
    obs = FakeSession(
        [
            {
                "request_id": "r1",
                "key_alias": "agent",
                "model_group": "chat",
                "model": "gpt-x",
                "started_at": started,
                "duration_ms": 800.0,
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "spend": 0.002,
                "status": "success",
            }
        ]
    )
    app = build_app(unit_settings, main=main, obs=obs)
    async with _client(app) as c:
        resp = await c.get("/admin/traces/t1")
    body = resp.json()
    assert body["trace_id"] == "t1"
    assert [s["span_id"] for s in body["spans"]] == ["a", "b"]
    assert body["spans"][1]["parent_id"] == "a" and body["spans"][0]["attrs"]["cited"] is True
    call = body["llm_calls"][0]
    assert call["request_id"] == "r1" and call["spend"] == 0.002 and call["status"] == "success"
    assert datetime.fromisoformat(call["started_at"]).utcoffset() == timedelta(0)
    assert obs.calls[0][1]["trace_id"] == "t1"


async def test_detail_without_obs_has_empty_llm_calls(
    unit_settings: ControlPlaneSettings,
) -> None:
    app = build_app(unit_settings, main=FakeSession([_span("a", None, "agent.message")]))
    async with _client(app) as c:
        resp = await c.get("/admin/traces/t1")
    assert resp.status_code == 200 and resp.json()["llm_calls"] == []
