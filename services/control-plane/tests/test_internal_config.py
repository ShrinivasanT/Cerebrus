"""Internal config distribution against a real Postgres: tokens, scoping, ETag, status."""

import secrets as pysecrets
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from control_plane.main import create_app
from control_plane.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration
AGENT, LLM = "agent-tok-" + pysecrets.token_hex(8), "llm-tok-" + pysecrets.token_hex(8)


@pytest.fixture
async def token_app(settings: ControlPlaneSettings, app: FastAPI) -> AsyncIterator[FastAPI]:
    """The shared app with per-service tokens set (settings objects are immutable copies)."""
    app.state.settings = settings.model_copy(
        update={"config_token_agent": SecretStr(AGENT), "config_token_llm_gateway": SecretStr(LLM)}
    )
    yield app
    app.state.settings = settings


@pytest.fixture
async def http(token_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=token_app), base_url="http://test"
    ) as c:
        yield c


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_payload_is_scoped_and_serves_decrypted_secrets(
    http: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    key = "sk-int-" + pysecrets.token_urlsafe(16)
    await http.put("/admin/settings/llm.openai_api_key", json={"value": key}, headers=admin_headers)
    await http.put(
        "/admin/settings/agent.llm_backend", json={"value": "gateway"}, headers=admin_headers
    )
    try:
        llm = await http.get("/internal/v1/config/llm-gateway", headers=_bearer(LLM))
        assert llm.status_code == 200
        assert llm.json()["values"]["llm.openai_api_key"] == key
        agent = await http.get("/internal/v1/config/agent", headers=_bearer(AGENT))
        assert agent.status_code == 200
        assert key not in agent.text
        assert agent.json()["values"]["agent.llm_backend"] == "gateway"
        assert set(agent.json()["values"]) <= {
            k for k in agent.json()["values"] if not k.startswith(("llm.", "oidc.", "signup."))
        }
        assert (
            await http.get("/internal/v1/config/llm-gateway", headers=_bearer(AGENT))
        ).status_code == 401
    finally:
        for k in ("llm.openai_api_key", "agent.llm_backend"):
            await http.delete(f"/admin/settings/{k}", headers=admin_headers)


async def test_etag_and_304_follow_revision_bumps(
    http: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    first = await http.get("/internal/v1/config/agent", headers=_bearer(AGENT))
    etag = first.headers["etag"]
    same = await http.get(
        "/internal/v1/config/agent", headers={**_bearer(AGENT), "If-None-Match": etag}
    )
    assert same.status_code == 304
    await http.put(
        "/admin/settings/agent.llm_backend", json={"value": "fake"}, headers=admin_headers
    )
    try:
        changed = await http.get(
            "/internal/v1/config/agent", headers={**_bearer(AGENT), "If-None-Match": etag}
        )
        assert changed.status_code == 200 and changed.headers["etag"] != etag
    finally:
        await http.delete("/admin/settings/agent.llm_backend", headers=admin_headers)


async def test_status_report_shows_in_admin_services(
    http: httpx.AsyncClient, token_app: FastAPI, admin_headers: dict[str, str]
) -> None:
    token_app.state.service_health_urls = {}
    revision = (await http.get("/internal/v1/config/agent", headers=_bearer(AGENT))).json()[
        "revision"
    ]
    resp = await http.post(
        "/internal/v1/status/agent",
        headers=_bearer(AGENT),
        json={"revision": revision, "ok": False, "error_code": "composio_key_missing"},
    )
    assert resp.status_code == 204
    rows = (await http.get("/admin/services", headers=admin_headers)).json()
    agent = next(r for r in rows if r["service"] == "agent")
    assert agent["state"] == "error" and agent["error_code"] == "composio_key_missing"
    await http.post(
        "/internal/v1/status/agent",
        headers=_bearer(AGENT),
        json={"revision": revision, "ok": True},
    )
    rows = (await http.get("/admin/services", headers=admin_headers)).json()
    assert next(r for r in rows if r["service"] == "agent")["state"] == "applied"


async def test_no_user_token_is_accepted(
    http: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    resp = await http.get("/internal/v1/config/agent", headers=admin_headers)
    assert resp.status_code == 401


def test_create_app_is_unaffected_by_missing_tokens(unit_settings: ControlPlaneSettings) -> None:
    assert create_app(unit_settings) is not None
