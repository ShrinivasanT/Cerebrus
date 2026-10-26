"""Phase 7 user portal: isolation of /me/* views, channels, connections and onboarding.

Unit: no /me/* route takes a user id from the caller. Integration (TEST_DATABASE_URL): another
user's trace is a 404, usage is the caller's own, Drive tokens never appear in a response, and
connections go through the agent (a recording fake here) or the vault (Drive).
"""

import json
import os
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import SecretStr
from sqlalchemy import select, text

from cb_common.db import create_engine, create_session_factory
from cb_common.jobs import JobType
from cb_common.models import Secret, UserDriveConnection
from control_plane import config_service, portal
from control_plane.agent_client import Entity
from control_plane.main import create_app
from control_plane.settings import ControlPlaneSettings

BRAIN_TOKEN = "pytest-brain-token"


# --- unit ---------------------------------------------------------------------------------


def _param_names(route: APIRoute) -> set[str]:
    dep = route.dependant
    names: set[str] = set()
    stack = [dep]
    while stack:
        d = stack.pop()
        for group in (d.path_params, d.query_params, d.body_params, d.header_params):
            names |= {p.alias or p.name for p in group}
        stack.extend(d.dependencies)
    return names


def test_no_me_route_accepts_a_user_id(unit_settings: ControlPlaneSettings) -> None:
    app = create_app(unit_settings)
    offenders = []
    for ctx in iter_route_contexts(app.routes):
        route = ctx.route
        if not isinstance(route, APIRoute) or not route.path.startswith("/me"):
            continue
        if {"user_id", "userId", "user"} & _param_names(route):
            offenders.append(route.path)
    assert not offenders, f"/me routes must take the user from the token only: {offenders}"


def test_drive_redirect_uri_is_under_the_dashboard(unit_settings: ControlPlaneSettings) -> None:
    cfg = unit_settings.model_copy(update={"dashboard_url": "https://brain.example.com/"})
    assert cfg.drive_redirect_uri == (
        "https://brain.example.com/api/me/connections/google_drive/callback"
    )


# --- integration --------------------------------------------------------------------------


class FakeAgentTools:
    """Stands in for the agent's internal API: instant connects, per-entity state."""

    def __init__(self) -> None:
        self.connected: set[tuple[str, str]] = set()
        self.calls: list[tuple[str, str, str]] = []

    async def connections(self, entity: Entity, toolkits: Sequence[str]) -> dict[str, bool]:
        return {tk: (str(entity), tk) in self.connected for tk in toolkits}

    async def connect(self, entity: Entity, toolkit: str, callback_url: str | None) -> str | None:
        self.calls.append(("connect", str(entity), toolkit))
        self.connected.add((str(entity), toolkit))
        return None

    async def disconnect(self, entity: Entity, toolkit: str) -> bool:
        self.calls.append(("disconnect", str(entity), toolkit))
        if (str(entity), toolkit) not in self.connected:
            return False
        self.connected.discard((str(entity), toolkit))
        return True


@pytest.fixture
def settings(settings: ControlPlaneSettings) -> ControlPlaneSettings:
    return settings.model_copy(
        update={
            "obs_database_url": os.environ.get("TEST_OBS_DATABASE_URL"),
            "config_token_brain": SecretStr(BRAIN_TOKEN),
            "channel_gateway_url": "http://127.0.0.1:1",  # unreachable: no bot username
        }
    )


@pytest.fixture
def agent(app: FastAPI) -> FakeAgentTools:
    fake = FakeAgentTools()
    app.state.agent_tools = fake
    return fake


@pytest.fixture
def drive_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIVE_USER_CONNECT_ENABLED", "true")
    monkeypatch.setenv("GOOGLE_DRIVE_MODE", "fake")
    config_service.invalidate_cache()


_INSERT = text(
    """
    INSERT INTO obs.trace_spans
        (trace_id, span_id, parent_id, span, service, started_at, duration_ms, status,
         user_id, attrs)
    VALUES (:trace_id, :span_id, :parent_id, :span, 'agent', :started_at, 12.5, 'ok',
            :user_id, CAST(:attrs AS jsonb))
    """
)


async def _seed_message(user_id: uuid.UUID) -> str:
    """One agent.message trace with a tool.read child for ``user_id``; returns its trace id."""
    url = os.environ.get("TEST_SPAN_WRITER_DATABASE_URL")
    if not url:
        pytest.skip("TEST_SPAN_WRITER_DATABASE_URL not set")
    engine = create_engine(url)
    trace_id = "pytest-" + uuid.uuid4().hex
    now = datetime.now(UTC)
    try:
        async with create_session_factory(engine)() as session:
            for span_id, parent, span in (("r", None, "agent.message"), ("t", "r", "tool.read")):
                await session.execute(
                    _INSERT,
                    {
                        "trace_id": trace_id,
                        "span_id": span_id,
                        "parent_id": parent,
                        "span": span,
                        "started_at": now,
                        "user_id": user_id,
                        "attrs": json.dumps({"outcome": "answered"} if parent is None else {}),
                    },
                )
            await session.commit()
    finally:
        await engine.dispose()
    return trace_id


@pytest.mark.integration
async def test_traces_and_usage_are_the_callers_own(
    client: httpx.AsyncClient, make_user: Any
) -> None:
    alice, alice_h = await make_user(roles=["member"])
    _, bob_h = await make_user(roles=["member"])
    trace_id = await _seed_message(alice.id)

    assert (await client.get(f"/me/traces/{trace_id}", headers=alice_h)).status_code == 200
    # Bob cannot tell alice's trace from a missing one.
    other = await client.get(f"/me/traces/{trace_id}", headers=bob_h)
    missing = await client.get(f"/me/traces/pytest-{uuid.uuid4().hex}", headers=bob_h)
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json()

    mine = (await client.get("/me/traces", headers=alice_h)).json()["items"]
    assert trace_id in {t["trace_id"] for t in mine}
    theirs = (await client.get("/me/traces", headers=bob_h)).json()["items"]
    assert trace_id not in {t["trace_id"] for t in theirs}

    today = datetime.now(UTC).date().isoformat()
    a_days = (await client.get("/me/usage/daily", headers=alice_h)).json()
    assert len(a_days) == 30 and a_days[-1]["day"] == today
    assert a_days[-1]["messages"] >= 1 and a_days[-1]["tool_calls"] >= 1
    b_days = (await client.get("/me/usage/daily", headers=bob_h)).json()
    assert sum(d["messages"] for d in b_days) == 0
    summary = (await client.get("/me/usage/summary", headers=alice_h)).json()
    assert summary["days"] == 30 and summary["messages"] >= 1


@pytest.mark.integration
async def test_member_gets_403_on_admin_portal_routes(
    client: httpx.AsyncClient, make_user: Any, agent: FakeAgentTools
) -> None:
    _, member = await make_user(roles=["member"])
    for method, path in (
        ("GET", "/admin/providers"),
        ("POST", "/admin/org-connections/github"),
        ("GET", f"/admin/user-connections?ids={uuid.uuid4()}"),
        ("GET", "/admin/traces"),
        ("GET", "/admin/usage/summary"),
    ):
        assert (await client.request(method, path, headers=member)).status_code == 403, path
    assert agent.calls == []


@pytest.mark.integration
async def test_access_profile_and_onboarding(client: httpx.AsyncClient, make_user: Any) -> None:
    _, headers = await make_user(roles=["member"])
    access = (await client.get("/me/access", headers=headers)).json()
    assert access["roles"] == ["member"]
    assert {t["toolkit"] for t in access["toolkits"]} <= {"gmail", "googlecalendar", "github"}
    assert (await client.get("/me", headers=headers)).json()["onboarded_at"] is None
    done = await client.post("/me/onboarding/complete", headers=headers)
    assert done.status_code == 200
    first = done.json()["onboarded_at"]
    again = await client.post("/me/onboarding/complete", headers=headers)
    assert again.json()["onboarded_at"] == first
    assert (await client.get("/me", headers=headers)).json()["onboarded_at"] == first


@pytest.mark.integration
async def test_pending_users_cannot_use_the_portal(
    client: httpx.AsyncClient, make_user: Any
) -> None:
    _, pending = await make_user(status="pending")
    for path in ("/me/usage/summary", "/me/traces", "/me/access", "/me/channels"):
        assert (await client.get(path, headers=pending)).status_code == 403, path
    assert (await client.post("/me/onboarding/complete", headers=pending)).status_code == 403


@pytest.mark.integration
async def test_channels_list_and_coming_soon(client: httpx.AsyncClient, make_user: Any) -> None:
    _, headers = await make_user(roles=["member"])
    rows = {c["id"]: c for c in (await client.get("/me/channels", headers=headers)).json()}
    assert rows["telegram"]["available"] and not rows["telegram"]["linked"]
    assert rows["whatsapp"]["available"] is False
    refused = await client.post("/me/link-codes", json={"channel": "whatsapp"}, headers=headers)
    assert refused.status_code == 422
    code = await client.post("/me/link-codes", json={"channel": "telegram"}, headers=headers)
    assert code.status_code == 201 and code.json()["deep_link"] is None  # no bot username


@pytest.mark.integration
async def test_composio_connections_go_through_the_agent(
    client: httpx.AsyncClient, make_user: Any, agent: FakeAgentTools, publisher: Any
) -> None:
    user, headers = await make_user(roles=["member"])
    started = await client.post("/me/connections/gmail/connect", headers=headers)
    assert started.status_code == 200 and started.json()["status"] == "connected"
    assert agent.calls == [("connect", str(user.id), "gmail")]
    rows = {c["provider"]: c for c in (await client.get("/me/connections", headers=headers)).json()}
    assert rows["gmail"]["status"] == "connected"
    assert rows["googlecalendar"]["status"] == "not_connected"
    assert "github" not in rows  # org-level: the admin's, never a user's
    assert (await client.post("/me/connections/github/connect", headers=headers)).status_code == 404
    gone = await client.delete("/me/connections/gmail", headers=headers)
    assert gone.status_code == 204
    assert (await client.delete("/me/connections/gmail", headers=headers)).status_code == 404


@pytest.mark.integration
async def test_drive_connect_needs_the_admin_switch(
    client: httpx.AsyncClient, make_user: Any, agent: FakeAgentTools, monkeypatch: Any
) -> None:
    monkeypatch.delenv("DRIVE_USER_CONNECT_ENABLED", raising=False)
    config_service.invalidate_cache()
    _, headers = await make_user(roles=["member"])
    resp = await client.post("/me/connections/google_drive/connect", headers=headers)
    assert resp.status_code == 409


@pytest.mark.integration
async def test_fake_drive_connect_stores_a_token_never_returned(
    app: FastAPI,
    client: httpx.AsyncClient,
    make_user: Any,
    agent: FakeAgentTools,
    publisher: Any,
    drive_enabled: None,
) -> None:
    user, headers = await make_user(roles=["member"])
    resp = await client.post("/me/connections/google_drive/connect", headers=headers)
    assert resp.status_code == 200 and resp.json() == {
        "provider": "google_drive",
        "redirect_url": None,
        "status": "connected",
    }
    assert (JobType.USER_DRIVE_BACKFILL, user.id) in publisher.jobs
    rows = {c["provider"]: c for c in (await client.get("/me/connections", headers=headers)).json()}
    assert rows["google_drive"]["status"] == "connected"
    assert rows["google_drive"]["account"] == user.email.lower()

    # The brain worker reads the credentials with its own token only.
    url = f"/internal/v1/drive-credentials/{user.id}"
    assert (await client.get(url, headers=headers)).status_code == 401
    brain = {"Authorization": f"Bearer {BRAIN_TOKEN}"}
    creds = await client.get(url, headers=brain)
    assert creds.status_code == 200 and creds.json()["mode"] == "fake"
    assert creds.json()["token"] is None

    status = await client.post(
        f"{url}/status", json={"ok": False, "error": "auth_failed"}, headers=brain
    )
    assert status.status_code == 204
    rows = {c["provider"]: c for c in (await client.get("/me/connections", headers=headers)).json()}
    assert rows["google_drive"]["status"] == "error"

    assert (await client.delete("/me/connections/google_drive", headers=headers)).status_code == 204
    assert (JobType.USER_DRIVE_DISCONNECT, user.id) in publisher.jobs
    async with app.state.session_factory() as session:
        assert await session.get(UserDriveConnection, user.id) is None
        name = portal.drive_secret_name(user.id)
        assert await session.scalar(select(Secret.id).where(Secret.name == name)) is None
    assert (await client.get(url, headers=brain)).status_code == 404


@pytest.mark.integration
async def test_admin_providers_and_org_connection(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    make_user: Any,
    agent: FakeAgentTools,
) -> None:
    listing = (await client.get("/admin/providers", headers=admin_headers)).json()
    by_id = {p["id"]: p for p in listing["providers"]}
    assert by_id["github"]["level"] == "org" and by_id["gmail"]["level"] == "user"
    assert by_id["github"]["org_status"] == "not_connected"
    assert listing["drive_redirect_uri"].endswith("/api/me/connections/google_drive/callback")

    resp = await client.post("/admin/org-connections/github", headers=admin_headers)
    assert resp.status_code == 200 and agent.calls[-1] == ("connect", "org", "github")
    listing = (await client.get("/admin/providers", headers=admin_headers)).json()
    assert {p["id"]: p for p in listing["providers"]}["github"]["org_status"] == "connected"
    assert (
        await client.post("/admin/org-connections/gmail", headers=admin_headers)
    ).status_code == 404

    user, headers = await make_user(roles=["member"])
    await client.post("/me/connections/googlecalendar/connect", headers=headers)
    rows = (
        await client.get(f"/admin/user-connections?ids={user.id}", headers=admin_headers)
    ).json()
    assert rows == [{"user_id": str(user.id), "channels": [], "providers": ["googlecalendar"]}]
    assert (
        await client.delete("/admin/org-connections/github", headers=admin_headers)
    ).status_code == 204


@pytest.mark.integration
async def test_admins_cannot_see_or_replace_a_users_drive_token(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    make_user: Any,
    agent: FakeAgentTools,
    publisher: Any,
    drive_enabled: None,
) -> None:
    user, headers = await make_user(roles=["member"])
    await client.post("/me/connections/google_drive/connect", headers=headers)
    name = portal.drive_secret_name(user.id)
    listed = (await client.get("/admin/secrets", headers=admin_headers)).json()
    assert name not in {s["name"] for s in listed}
    put = await client.put(
        f"/admin/secrets/{name}", json={"value": "x" * 16}, headers=admin_headers
    )
    assert put.status_code == 409
    assert (await client.delete(f"/admin/secrets/{name}", headers=admin_headers)).status_code == 409
    await client.delete("/me/connections/google_drive", headers=headers)
