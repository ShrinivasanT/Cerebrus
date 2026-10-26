"""Routes: auth, shapes, validation, R5, logging, body cap, health, docs."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from structlog.testing import capture_logs

from brain.access import ChunkHit, GraphEntity, GraphRelation, GraphResult
from brain.embedding import EmbeddingError, FakeEmbedder
from brain_api.main import create_app
from brain_api.testing import AUTH, USER_ID, Backend, FakeSessionFactory, make_settings
from cb_common.logging import trace_id_var

ROUTES = {
    "/v1/search": {"user_id": None, "query": "q"},
    "/v1/citations/verify": {"user_id": None, "chunk_ids": []},
    "/v1/graph/neighbors": {"user_id": None, "entity": "x"},
}


def hit() -> ChunkHit:
    return ChunkHit(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        external_id="ext-1",
        title="Doc",
        url=None,
        source_type="google_drive",
        level="public",
        text="body",
        score=0.5,
    )


# --- auth ---------------------------------------------------------------------------------


@pytest.mark.parametrize("path", sorted(ROUTES))
@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic unit-test-token"}],
)
async def test_bad_auth_is_401_empty(
    client: httpx.AsyncClient, backend: Backend, path: str, headers: dict[str, str]
) -> None:
    resp = await client.post(path, json=ROUTES[path], headers={"Authorization": ""} | headers)
    assert resp.status_code == 401
    assert resp.content == b""
    assert backend.calls == []


async def test_unauthenticated_malformed_body_is_still_401(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/v1/search", content=b"{nope", headers={"Authorization": "", "content-type": "x/y"}
    )
    assert resp.status_code == 401
    assert resp.content == b""


async def test_right_token_ok(client: httpx.AsyncClient) -> None:
    assert (await client.post("/v1/search", json=ROUTES["/v1/search"])).status_code == 200


# --- search -------------------------------------------------------------------------------


async def test_search_shape_and_args(
    client: httpx.AsyncClient, backend: Backend, sessions: FakeSessionFactory
) -> None:
    h = hit()
    backend.hits = [h]
    resp = await client.post(
        "/v1/search",
        json={
            "user_id": str(USER_ID),
            "query": "robot",
            "limit": 3,
            "source_types": ["google_drive"],
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {"results": [h.model_dump(mode="json")]}
    assert [c[0] for c in backend.calls] == ["ctx", "search"]
    assert backend.calls[1][2] == {"source_types": ["google_drive"], "limit": 3}
    assert len(sessions.sessions) == 1 and sessions.sessions[0].began == 1


async def test_search_default_limit(client: httpx.AsyncClient, backend: Backend) -> None:
    await client.post("/v1/search", json={"user_id": None, "query": "q"})
    assert backend.calls[1][2]["limit"] == 8


@pytest.mark.parametrize(
    "body",
    [
        {"user_id": None, "query": ""},
        {"user_id": None, "query": "x" * 1001},
        {"user_id": None, "query": "q", "limit": 0},
        {"user_id": None, "query": "q", "limit": 21},
        {"query": "q"},
        {"user_id": "not-a-uuid", "query": "q"},
    ],
)
async def test_search_validation(client: httpx.AsyncClient, body: dict[str, object]) -> None:
    resp = await client.post("/v1/search", json=body)
    assert resp.status_code == 422


async def test_search_limits_accepted(client: httpx.AsyncClient) -> None:
    for body in (
        {"user_id": None, "query": "x" * 1000, "limit": 20},
        {"user_id": None, "query": "x", "limit": 1},
    ):
        assert (await client.post("/v1/search", json=body)).status_code == 200


async def test_validation_error_does_not_echo_input(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/v1/search", json={"user_id": None, "query": "SECRETQUERY", "limit": 99}
    )
    assert resp.status_code == 422
    assert "SECRETQUERY" not in resp.text
    assert "input" not in resp.json()["detail"][0]


async def test_embedding_failure_is_503(
    backend: Backend, sessions: FakeSessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    import brain_api.main as main

    async def boom(*_: object, **__: object) -> list[ChunkHit]:
        raise EmbeddingError("gateway down")

    monkeypatch.setattr(main, "secure_search", boom)
    app = create_app(make_settings(), embedder=FakeEmbedder(8), session_factory=sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": "Bearer unit-test-token"},
    ) as c:
        resp = await c.post("/v1/search", json=ROUTES["/v1/search"])
    assert resp.status_code == 503
    assert "gateway down" not in resp.text


# --- citations ----------------------------------------------------------------------------


async def test_verify_shape(client: httpx.AsyncClient, backend: Backend) -> None:
    ids = [uuid.uuid4() for _ in range(3)]
    backend.allowed = {ids[0], ids[2]}
    resp = await client.post(
        "/v1/citations/verify", json={"user_id": None, "chunk_ids": [str(i) for i in ids]}
    )
    assert resp.status_code == 200
    assert set(resp.json()) == {"allowed"}
    assert set(resp.json()["allowed"]) == {str(ids[0]), str(ids[2])}


async def test_verify_limits(client: httpx.AsyncClient) -> None:
    ok = [str(uuid.uuid4()) for _ in range(100)]
    assert (
        await client.post("/v1/citations/verify", json={"user_id": None, "chunk_ids": ok})
    ).status_code == 200
    too_many = [*ok, str(uuid.uuid4())]
    assert (
        await client.post("/v1/citations/verify", json={"user_id": None, "chunk_ids": too_many})
    ).status_code == 422
    assert (
        await client.post("/v1/citations/verify", json={"user_id": None, "chunk_ids": ["nope"]})
    ).status_code == 422


# --- graph --------------------------------------------------------------------------------


async def test_graph_shape(client: httpx.AsyncClient, backend: Backend) -> None:
    backend.graph = GraphResult(
        entities=[GraphEntity(name="Robot Arm", type="project")],
        relations=[GraphRelation(source="Robot Arm", target="Alice", relation="owned_by")],
    )
    resp = await client.post(
        "/v1/graph/neighbors", json={"user_id": None, "entity": "robot arm", "limit": 5}
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "entities": [{"name": "Robot Arm", "type": "project"}],
        "relations": [{"source": "Robot Arm", "target": "Alice", "relation": "owned_by"}],
    }
    assert backend.calls[1] == ("graph", ("robot arm",), {"limit": 5})


@pytest.mark.parametrize("limit", [0, 51])
async def test_graph_limit_validation(client: httpx.AsyncClient, limit: int) -> None:
    resp = await client.post(
        "/v1/graph/neighbors", json={"user_id": None, "entity": "x", "limit": limit}
    )
    assert resp.status_code == 422


async def test_graph_limit_50_ok(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/v1/graph/neighbors", json={"user_id": None, "entity": "x", "limit": 50}
    )
    assert resp.status_code == 200


# --- R5: empty context looks like no matches ----------------------------------------------


async def test_empty_ctx_matches_no_matches(client: httpx.AsyncClient, backend: Backend) -> None:
    uid = str(USER_ID)
    bodies = {
        "/v1/search": {"user_id": uid, "query": "salary"},
        "/v1/citations/verify": {"user_id": uid, "chunk_ids": [str(uuid.uuid4())]},
        "/v1/graph/neighbors": {"user_id": uid, "entity": "salary"},
    }
    # Baseline: a visible context that simply matches nothing.
    baseline = {p: await client.post(p, json=b) for p, b in bodies.items()}
    backend.empty_ctx()
    for path, body in bodies.items():
        resp = await client.post(path, json=body)
        assert resp.status_code == baseline[path].status_code == 200
        assert resp.content == baseline[path].content
    assert baseline["/v1/search"].json() == {"results": []}
    assert baseline["/v1/citations/verify"].json() == {"allowed": []}
    assert baseline["/v1/graph/neighbors"].json() == {"entities": [], "relations": []}


# --- logging ------------------------------------------------------------------------------


async def test_logs_have_no_query_or_text(client: httpx.AsyncClient, backend: Backend) -> None:
    backend.hits = [hit()]
    with capture_logs() as logs:
        await client.post("/v1/search", json={"user_id": str(USER_ID), "query": "TOPSECRETQUERY"})
        await client.post(
            "/v1/graph/neighbors", json={"user_id": str(USER_ID), "entity": "TOPSECRETENTITY"}
        )
    reqs = [e for e in logs if e["event"] == "brain_api_request"]
    assert [e["route"] for e in reqs] == ["/v1/search", "/v1/graph/neighbors"]
    first = reqs[0]
    assert first["user_id"] == str(USER_ID)
    assert first["query_len"] == len("TOPSECRETQUERY")
    assert first["result_count"] == 1
    assert "duration_ms" in first
    dump = repr(logs)
    assert "TOPSECRET" not in dump
    assert "body" not in {k for e in logs for k in e}


# --- body cap, health, docs ---------------------------------------------------------------


async def test_oversized_body_413(client: httpx.AsyncClient, backend: Backend) -> None:
    resp = await client.post(
        "/v1/search", json={"user_id": None, "query": "q", "source_types": ["x" * 70_000]}
    )
    assert resp.status_code == 413
    assert backend.calls == []


async def test_health(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz", headers={"Authorization": ""})
    assert resp.status_code == 200
    assert resp.headers["x-trace-id"]
    ready = await client.get("/readyz", headers={"Authorization": ""})
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"db": "ok"}


async def test_readyz_gateway_check_only_for_gateway_backend(
    sessions: FakeSessionFactory,
) -> None:
    app = create_app(
        make_settings(
            embeddings_backend="gateway",
            litellm_brain_key="k",
            embedding_model="m",
            litellm_url="http://127.0.0.1:1",
        ),
        session_factory=sessions,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        resp = await c.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"] == {"db": "ok", "gateway": "error"}


async def test_no_docs_in_production(sessions: FakeSessionFactory) -> None:
    app = create_app(make_settings(app_env="production"), session_factory=sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await c.get(path)).status_code == 404


async def test_docs_in_development(sessions: FakeSessionFactory) -> None:
    app = create_app(make_settings(app_env="development"), session_factory=sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (await c.get("/openapi.json")).status_code == 200


# --- spans --------------------------------------------------------------------------------


class RecordingSpans:
    def __init__(self) -> None:
        self.spans: list[tuple[str, uuid.UUID | None, dict[str, object], str | None]] = []

    @asynccontextmanager
    async def span(
        self, name: str, *, user_id: uuid.UUID | None = None, **attrs: object
    ) -> AsyncIterator[object]:
        data = dict(attrs)
        error: list[str] = []

        class Handle:
            def set(self, **more: object) -> None:
                data.update(more)

            def fail(self, code: str) -> None:
                error.append(code)

        try:
            yield Handle()
        except Exception as exc:
            error.append(type(exc).__name__)
            raise
        finally:
            self.spans.append((name, user_id, data, error[0] if error else None))


def traced_client(spans: RecordingSpans, sessions: FakeSessionFactory) -> httpx.AsyncClient:
    app = create_app(
        make_settings(), embedder=FakeEmbedder(8), session_factory=sessions, spans=spans
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=AUTH
    )


async def test_search_records_a_server_span(backend: Backend, sessions: FakeSessionFactory) -> None:
    backend.hits = [hit(), hit()]
    spans = RecordingSpans()
    async with traced_client(spans, sessions) as c:
        resp = await c.post("/v1/search", json={"user_id": str(USER_ID), "query": "SECRETQ"})
    assert resp.status_code == 200
    assert spans.spans == [
        (
            "brain.search",
            USER_ID,
            {"side": "server", "query_len": 7, "result_count": 2},
            None,
        )
    ]
    assert "SECRETQ" not in repr(spans.spans)


async def test_verify_records_a_span(backend: Backend, sessions: FakeSessionFactory) -> None:
    chunk = uuid.uuid4()
    backend.allowed = {chunk}
    spans = RecordingSpans()
    async with traced_client(spans, sessions) as c:
        await c.post("/v1/citations/verify", json={"user_id": None, "chunk_ids": [str(chunk)]})
    name, user_id, attrs, error = spans.spans[0]
    assert (name, user_id, error) == ("brain.verify", None, None)
    assert attrs["result_count"] == 1


async def test_embedding_failure_marks_the_span(
    backend: Backend, sessions: FakeSessionFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    import brain_api.main as main

    async def boom(*_: object, **__: object) -> list[ChunkHit]:
        raise EmbeddingError("gateway down")

    monkeypatch.setattr(main, "secure_search", boom)
    spans = RecordingSpans()
    async with traced_client(spans, sessions) as c:
        resp = await c.post("/v1/search", json={"user_id": None, "query": "q"})
    assert resp.status_code == 503
    assert spans.spans[0][3] == "_EmbeddingUnavailable"


async def test_the_incoming_trace_header_is_kept(
    backend: Backend, sessions: FakeSessionFactory
) -> None:
    seen: list[str | None] = []

    class Capture(RecordingSpans):
        @asynccontextmanager
        async def span(self, name: str, **kw: object) -> AsyncIterator[object]:  # type: ignore[override]
            seen.append(trace_id_var.get())
            async with super().span(name, **kw) as handle:  # type: ignore[arg-type]
                yield handle

    async with traced_client(Capture(), sessions) as c:
        resp = await c.post(
            "/v1/search",
            json={"user_id": None, "query": "q"},
            headers={"x-trace-id": "trace-abc"},
        )
    assert seen == ["trace-abc"]
    assert resp.headers["x-trace-id"] == "trace-abc"
