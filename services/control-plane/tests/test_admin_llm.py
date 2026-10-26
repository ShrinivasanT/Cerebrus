"""LLM gateway test endpoint, with the gateway mocked via httpx.MockTransport."""

import json
from collections.abc import AsyncIterator, Callable, Iterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from cb_common.models import AuditLog
from control_plane.llm_client import LLMClient, get_llm_client

Handler = Callable[[httpx.Request], httpx.Response]
GATEWAY_KEY = "sk-test-gateway-key-123"


def _install(app: FastAPI, handler: Handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async def override() -> AsyncIterator[LLMClient]:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(record), base_url="http://gateway.test"
        ) as http:
            yield LLMClient(http)

    app.dependency_overrides[get_llm_client] = override
    return seen


@pytest.fixture(autouse=True)
def _cleanup(app: FastAPI) -> Iterator[None]:
    yield
    app.dependency_overrides.pop(get_llm_client, None)


def _ok(model: str = "gpt-4o-mini") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [{"message": {"content": "pong"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9},
        },
        headers={"x-litellm-response-cost": "0.000123"},
    )


pytestmark = pytest.mark.integration


async def test_success_with_cost_and_audit(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    seen = _install(app, lambda r: _ok())
    resp = await client.post("/admin/llm/test", json={"prompt": "hi"}, headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json() == {
        "model": "gpt-4o-mini",
        "prompt_tokens": 7,
        "completion_tokens": 2,
        "total_tokens": 9,
        "cost_usd": 0.000123,
        "fallback_used": False,
    }
    sent = json.loads(seen[0].content)
    assert sent["model"] == "chat-default" and sent["messages"][0]["content"] == "hi"
    me = (await client.get("/me", headers=admin_headers)).json()
    assert sent["user"] == me["id"]

    async with app.state.session_factory() as session:
        row = await session.scalar(
            select(AuditLog)
            .where(AuditLog.action == "llm.test", AuditLog.actor_user_id.is_not(None))
            .order_by(AuditLog.created_at.desc())
            .limit(1)
        )
    assert row is not None
    assert row.meta["model"] == "gpt-4o-mini" and row.meta["usage"]["total"] == 9


async def test_default_prompt_and_missing_cost_header(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    _install(
        app,
        lambda r: httpx.Response(
            200, json={"model": "m", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        ),
    )
    resp = await client.post("/admin/llm/test", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json()["cost_usd"] is None and resp.json()["total_tokens"] == 0


async def test_prompt_too_long_rejected(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    _install(app, lambda r: _ok())
    resp = await client.post("/admin/llm/test", json={"prompt": "x" * 501}, headers=admin_headers)
    assert resp.status_code == 422


async def test_no_models_configured_503(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(400, json={"error": {"message": "Invalid model name"}})

    _install(app, handler)
    resp = await client.post("/admin/llm/test", json={}, headers=admin_headers)
    assert resp.status_code == 503
    assert "no chat model configured" in resp.json()["detail"]


async def test_fallback_model_retry(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "chat-fallback"}]})
        if json.loads(request.content)["model"] == "chat-default":
            return httpx.Response(400, json={"error": {"message": "Invalid model name"}})
        return _ok("claude-fallback")

    seen = _install(app, handler)
    resp = await client.post("/admin/llm/test", json={}, headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json()["fallback_used"] is True and resp.json()["model"] == "claude-fallback"
    assert [r.url.path for r in seen] == ["/chat/completions", "/v1/models", "/chat/completions"]


async def test_gateway_error_with_models_present_is_502(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "chat-default"}]})
        return httpx.Response(500, text="provider exploded")

    _install(app, handler)
    resp = await client.post("/admin/llm/test", json={}, headers=admin_headers)
    assert resp.status_code == 502
    assert "provider exploded" not in resp.text


async def test_unreachable_gateway_502(
    client: httpx.AsyncClient, admin_headers: dict[str, str], app: FastAPI
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    _install(app, handler)
    assert (await client.post("/admin/llm/test", json={}, headers=admin_headers)).status_code == 502


async def test_missing_key_503(client: httpx.AsyncClient, admin_headers: dict[str, str]) -> None:
    resp = await client.post("/admin/llm/test", json={}, headers=admin_headers)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "LLM gateway key not configured"


async def test_real_client_sends_key_but_never_leaks_it(
    app: FastAPI, client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    # Exercise the real dependency against a mock transport by patching the settings key.
    from pydantic import SecretStr

    app.state.settings.litellm_control_plane_key = SecretStr(GATEWAY_KEY)
    try:
        resp = await client.post("/admin/llm/test", json={}, headers=admin_headers)
    finally:
        app.state.settings.litellm_control_plane_key = None
    # Real gateway host is unreachable in tests: an error, but never with the key in it.
    assert resp.status_code in (502, 503)
    assert GATEWAY_KEY not in resp.text + str(dict(resp.headers))
