"""GET /admin/services against a real Postgres, with fake health endpoints."""

import httpx
import pytest
from fastapi import FastAPI

pytestmark = pytest.mark.integration


async def test_lists_polling_and_health_only_services(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if request.url.host == "agent" else 500)

    app.state.service_health_urls = {
        "agent": "http://agent/healthz",
        "llm-gateway": "http://llm/healthz",
        "brain": None,
        "brain-api": "http://brain-api/healthz",
    }
    app.state.service_health_transport = httpx.MockTransport(handler)
    resp = await client.get("/admin/services", headers=admin_headers)
    assert resp.status_code == 200
    rows = {r["service"]: r for r in resp.json()}
    assert list(rows) == [
        "llm-gateway", "channel-gateway", "event-receiver", "agent", "brain",
        "brain-api", "control-plane",
    ]  # fmt: skip
    assert rows["agent"]["healthy"] is True and rows["agent"]["polls"] is True
    assert rows["llm-gateway"]["healthy"] is False
    assert rows["brain"]["healthy"] is None
    assert rows["control-plane"]["healthy"] is True and rows["control-plane"]["state"] == "applied"
    assert rows["brain-api"]["polls"] is False
    assert all(r["current_revision"] == rows["agent"]["current_revision"] for r in rows.values())
