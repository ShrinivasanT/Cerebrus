"""Health routes."""

import httpx


async def test_healthz(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers["x-trace-id"]


async def test_readyz_reports_each_check(client: httpx.AsyncClient) -> None:
    # The fake store is healthy; RabbitMQ is deliberately unreachable (127.0.0.1:1).
    resp = await client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"] == {"db": "ok", "queue": "error"}
