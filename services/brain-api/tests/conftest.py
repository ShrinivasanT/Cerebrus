"""Fixtures: fake sessions and a patched access layer, so no database is needed."""

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx
import pytest

import brain_api.main as main
from brain.access import GraphResult
from brain.embedding import FakeEmbedder
from brain_api.main import create_app
from brain_api.testing import AUTH, Backend, FakeSessionFactory, make_settings
from cb_policy import AccessContext


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> Backend:
    b = Backend()

    async def fake_ctx(session: Any, user_id: UUID | None) -> AccessContext:
        b.calls.append(("ctx", (user_id,), {}))
        return b.ctx

    async def fake_search(session: Any, embedder: Any, ctx: Any, query: str, **kw: Any) -> Any:
        b.calls.append(("search", (query,), kw))
        return b.hits

    async def fake_verify(session: Any, ctx: Any, chunk_ids: Any) -> set[UUID]:
        b.calls.append(("verify", (list(chunk_ids),), {}))
        return b.allowed

    async def fake_graph(session: Any, ctx: Any, entity: str, **kw: Any) -> GraphResult:
        b.calls.append(("graph", (entity,), kw))
        return b.graph

    monkeypatch.setattr(main, "build_access_context", fake_ctx)
    monkeypatch.setattr(main, "secure_search", fake_search)
    monkeypatch.setattr(main, "verify_citations", fake_verify)
    monkeypatch.setattr(main, "graph_neighbors", fake_graph)
    return b


@pytest.fixture
def sessions() -> FakeSessionFactory:
    return FakeSessionFactory()


@pytest.fixture
async def client(
    backend: Backend, sessions: FakeSessionFactory
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(make_settings(), embedder=FakeEmbedder(8), session_factory=sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=AUTH
    ) as c:
        yield c
