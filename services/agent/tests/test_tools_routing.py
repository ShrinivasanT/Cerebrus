"""Org-level toolkits act as the shared org entity; user-level ones as the requesting user."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent.handler import LiveParts
from agent.internal_api import build_internal_router
from agent.ports import ToolCall, ToolError
from agent.tools.catalog import ALL_TOOLKITS, GITHUB, GMAIL
from agent.tools.fake import FakeToolGateway
from agent.tools.routing import ORG_USER_ID, OrgRoutingGateway, composio_user_id

USER = uuid.uuid4()
TOKEN = "pytest-internal-token"


def _gateway() -> tuple[OrgRoutingGateway, FakeToolGateway]:
    inner = FakeToolGateway(ALL_TOOLKITS)
    return OrgRoutingGateway(inner, [GITHUB]), inner


def test_composio_user_id() -> None:
    assert composio_user_id(ORG_USER_ID) == "org"
    assert composio_user_id(USER) == str(USER)


async def test_org_toolkit_runs_as_the_org_account() -> None:
    gw, inner = _gateway()
    inner.connect_now(ORG_USER_ID, GITHUB)
    result = await gw.execute(USER, ToolCall(slug="GITHUB_LIST_PULL_REQUESTS"))
    assert result.ok
    # The user's own GitHub connection is irrelevant; mail stays the user's.
    with pytest.raises(ToolError):
        await gw.execute(USER, ToolCall(slug="GMAIL_FETCH_EMAILS"))
    inner.connect_now(USER, GMAIL)
    assert (await gw.execute(USER, ToolCall(slug="GMAIL_FETCH_EMAILS"))).ok


async def test_connections_merge_user_and_org_in_order() -> None:
    gw, inner = _gateway()
    inner.connect_now(ORG_USER_ID, GITHUB)
    conns = await gw.connections(USER, ALL_TOOLKITS)
    assert [(c.toolkit, c.connected) for c in conns] == [
        ("gmail", False),
        ("googlecalendar", False),
        ("github", True),
    ]
    specs = await gw.tools(USER, ALL_TOOLKITS)
    assert [s.toolkit for s in specs] == sorted(
        [s.toolkit for s in specs], key=lambda t: ALL_TOOLKITS.index(t)
    )


async def test_users_cannot_connect_or_remove_the_org_account() -> None:
    gw, inner = _gateway()
    with pytest.raises(ToolError):
        await gw.connect(USER, GITHUB)
    with pytest.raises(ToolError):
        await gw.disconnect(USER, GITHUB)
    assert await gw.connect_entity(ORG_USER_ID, GITHUB) is None
    assert (ORG_USER_ID, GITHUB) in inner.connected


def _client(parts: LiveParts) -> TestClient:
    app = FastAPI()
    app.include_router(build_internal_router(TOKEN, lambda: parts))
    return TestClient(app)


def _parts() -> tuple[LiveParts, FakeToolGateway]:
    gw, inner = _gateway()
    answerer: Any = object()
    return LiveParts(answerer=answerer, gateway=gw, toolkits=tuple(ALL_TOOLKITS)), inner


def test_internal_api_needs_the_token() -> None:
    parts, _ = _parts()
    client = _client(parts)
    assert client.get(f"/internal/v1/tools/{USER}/connections").status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert client.get(f"/internal/v1/tools/{USER}/connections", headers=bad).status_code == 401


def test_internal_api_scopes_toolkits_by_entity() -> None:
    parts, inner = _parts()
    client = _client(parts)
    h = {"Authorization": f"Bearer {TOKEN}"}
    rows = client.get(f"/internal/v1/tools/{USER}/connections", headers=h).json()
    assert [r["toolkit"] for r in rows["connections"]] == ["gmail", "googlecalendar"]
    org = client.get("/internal/v1/tools/org/connections", headers=h).json()
    assert [r["toolkit"] for r in org["connections"]] == ["github"]

    # A user cannot connect the org toolkit, and the org entity no user toolkit.
    assert client.post(f"/internal/v1/tools/{USER}/connect/github", headers=h).status_code == 409
    assert client.post("/internal/v1/tools/org/connect/gmail", headers=h).status_code == 409

    ok = client.post(f"/internal/v1/tools/{USER}/connect/gmail", json={}, headers=h)
    assert ok.status_code == 200 and ok.json() == {"redirect_url": None}
    assert (USER, "gmail") in inner.connected
    assert client.post("/internal/v1/tools/org/connect/github", headers=h).status_code == 200
    assert (ORG_USER_ID, "github") in inner.connected
    gone = client.delete(f"/internal/v1/tools/{USER}/connections/gmail", headers=h)
    assert gone.json() == {"removed": True}
    zero = str(uuid.UUID(int=0))
    assert client.get(f"/internal/v1/tools/{zero}/connections", headers=h).status_code == 404


def test_internal_api_with_tools_off() -> None:
    answerer: Any = object()
    client = _client(LiveParts(answerer=answerer))
    h = {"Authorization": f"Bearer {TOKEN}"}
    assert client.get(f"/internal/v1/tools/{USER}/connections", headers=h).json() == {
        "connections": []
    }
    assert client.post(f"/internal/v1/tools/{USER}/connect/gmail", headers=h).status_code == 409


async def test_chat_connect_for_an_org_toolkit_points_to_the_admin() -> None:
    from agent.ports import ORG_MANAGED_TEXT
    from agent.tool_flow import ToolContext, connect_reply

    gw, inner = _gateway()
    unused: Any = None
    ctx = ToolContext(
        user_id=USER, gateway=gw, toolkits=tuple(ALL_TOOLKITS), pending=unused, audit=unused
    )
    assert ctx.is_org(GITHUB) and not ctx.is_org(GMAIL)
    reply = await connect_reply(ctx, GITHUB)
    assert reply.text == ORG_MANAGED_TEXT.format(label="GitHub")
    assert (USER, GITHUB) not in inner.connected and (ORG_USER_ID, GITHUB) not in inner.connected
    assert (await connect_reply(ctx, GMAIL)).text == "Connected Gmail. Ask again."
