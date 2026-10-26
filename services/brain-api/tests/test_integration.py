"""Boots the app against the real database (as brain_search) with the fake embedder."""

import os

import httpx
import pytest

from brain.embedding import FakeEmbedder
from brain_api.main import create_app
from brain_api.testing import make_settings

DB_URL = os.environ.get("TEST_BRAIN_SEARCH_DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DB_URL, reason="TEST_BRAIN_SEARCH_DATABASE_URL is not set"),
]


async def test_anonymous_search_returns_results_key() -> None:
    assert DB_URL is not None
    app = create_app(make_settings(database_url=DB_URL), embedder=FakeEmbedder(1536))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer unit-test-token"},
        ) as c,
    ):
        resp = await c.post("/v1/search", json={"user_id": None, "query": "handbook"})
    assert resp.status_code == 200
    assert "results" in resp.json()
