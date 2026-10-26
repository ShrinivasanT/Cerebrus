from __future__ import annotations

import json
import uuid

import httpx
import pytest

from agent.brain_client import HttpBrainClient
from agent.ports import BrainUnavailableError

TOKEN = "secret-token"
CID = uuid.uuid4()


def hit(chunk_id: uuid.UUID = CID) -> dict[str, object]:
    return {
        "chunk_id": str(chunk_id),
        "document_id": str(uuid.uuid4()),
        "external_id": "doc1",
        "title": "T",
        "url": "https://x.test/d",
        "source_type": "google_drive",
        "level": "public",
        "text": "hello",
        "score": 0.5,
    }


def client(handler: httpx.MockTransport, **kw: object) -> HttpBrainClient:
    http = httpx.AsyncClient(transport=handler)
    return HttpBrainClient("http://brain:8002/", TOKEN, http=http, **kw)  # type: ignore[arg-type]


async def test_search_request_and_parse() -> None:
    seen: list[httpx.Request] = []

    def respond(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"results": [hit()]})

    uid = uuid.uuid4()
    c = client(httpx.MockTransport(respond), source_types=["alias"])
    hits = await c.search(uid, "q" * 2000, 5)
    assert hits[0].chunk_id == CID
    req = seen[0]
    assert str(req.url) == "http://brain:8002/v1/search"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    body = json.loads(req.content)
    assert body["user_id"] == str(uid)
    assert len(body["query"]) == 1000
    assert body["limit"] == 5
    assert body["source_types"] == ["alias"]


async def test_search_anonymous_sends_null_and_no_source_types() -> None:
    bodies: list[dict[str, object]] = []

    def respond(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"results": []})

    assert await client(httpx.MockTransport(respond)).search(None, "q", 8) == []
    assert bodies[0]["user_id"] is None
    assert "source_types" not in bodies[0]


@pytest.mark.parametrize("status", [401, 422, 500, 503])
async def test_non_2xx_is_unavailable(status: int) -> None:
    c = client(httpx.MockTransport(lambda _: httpx.Response(status)))
    with pytest.raises(BrainUnavailableError):
        await c.search(None, "q", 8)
    with pytest.raises(BrainUnavailableError):
        await c.verify(None, [CID])


async def test_network_error_is_unavailable() -> None:
    def boom(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(BrainUnavailableError):
        await client(httpx.MockTransport(boom)).search(None, "q", 8)


async def test_bad_body_is_unavailable() -> None:
    c = client(httpx.MockTransport(lambda _: httpx.Response(200, json={"nope": 1})))
    with pytest.raises(BrainUnavailableError):
        await c.search(None, "q", 8)
    c = client(httpx.MockTransport(lambda _: httpx.Response(200, text="not json")))
    with pytest.raises(BrainUnavailableError):
        await c.verify(None, [CID])


async def test_verify() -> None:
    other = uuid.uuid4()
    bodies: list[dict[str, object]] = []

    def respond(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"allowed": [str(CID)]})

    c = client(httpx.MockTransport(respond))
    assert await c.verify(None, [CID, other, CID]) == {CID}
    assert bodies[0]["chunk_ids"] == [str(CID), str(other)]
    assert bodies[0]["user_id"] is None


async def test_verify_empty_makes_no_request() -> None:
    def respond(_: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    assert await client(httpx.MockTransport(respond)).verify(None, []) == set()


async def test_verify_batches_over_100() -> None:
    calls = 0

    def respond(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"allowed": json.loads(req.content)["chunk_ids"]})

    ids = [uuid.uuid4() for _ in range(150)]
    assert await client(httpx.MockTransport(respond)).verify(None, ids) == set(ids)
    assert calls == 2


def test_repr_redacts_token() -> None:
    c = HttpBrainClient("http://brain:8002", TOKEN)
    assert TOKEN not in repr(c)
    assert TOKEN not in str(c)


async def test_trace_id_is_forwarded() -> None:
    from cb_common.logging import trace_id_var

    seen: list[httpx.Request] = []

    def respond(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"results": []})

    token = trace_id_var.set("trace-123")
    try:
        await client(httpx.MockTransport(respond)).search(None, "q", 3)
    finally:
        trace_id_var.reset(token)
    assert seen[0].headers["x-trace-id"] == "trace-123"


async def test_owned_client_has_the_trace_hook() -> None:
    from cb_common.http import add_trace_header

    brain = HttpBrainClient("http://brain:8002", TOKEN)
    assert add_trace_header in brain._http.event_hooks["request"]
    await brain.aclose()
