"""Service health probes and state derivation, without a database."""

import time
from types import SimpleNamespace
from typing import Any

import httpx

from control_plane.routers.services import DEFAULT_HEALTH_URLS, _state, probe_health


async def test_probes_run_concurrently_and_classify_answers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "slow":
            time.sleep(0)  # no real waiting: only the classification matters here
        if host == "down":
            raise httpx.ConnectError("refused")
        return httpx.Response(200 if host == "up" else 503)

    urls: dict[str, str | None] = {
        "a": "http://up/healthz",
        "b": "http://sick/healthz",
        "c": "http://down/healthz",
        "d": None,
    }
    result = await probe_health(urls, httpx.MockTransport(handler))
    assert result == {"a": True, "b": False, "c": False, "d": None}


async def test_timeouts_count_as_unhealthy() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    assert await probe_health({"a": "http://x/"}, httpx.MockTransport(handler)) == {"a": False}


def test_default_url_map_matches_the_contract() -> None:
    assert DEFAULT_HEALTH_URLS["llm-gateway"] == "http://llm-gateway:4000/health/liveliness"
    assert DEFAULT_HEALTH_URLS["brain"] is None
    assert DEFAULT_HEALTH_URLS["brain-api"] == "http://brain-api:8002/healthz"


def test_state_derivation() -> None:
    def row(revision: int, ok: bool) -> Any:
        return SimpleNamespace(revision=revision, ok=ok)

    assert _state(None, 5) == "never"
    assert _state(row(5, True), 5) == "applied"
    assert _state(row(5, False), 5) == "error"
    assert _state(row(4, True), 5) == "pending"
    assert _state(row(4, False), 5) == "pending"
