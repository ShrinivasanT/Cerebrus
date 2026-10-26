"""R5: forbidden and nonexistent look identical; absent callers look like no-match callers."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from .acl_support import (
    BROAD,
    PRESS,
    SALARY,
    SUITE_MARKS,
    Api,
    Env,
    Planted,
    World,
    user_body,
)

pytestmark = SUITE_MARKS

ROUTES: dict[str, dict[str, Any]] = {
    "/v1/search": {"user_id": None, "query": "robot arm"},
    "/v1/citations/verify": {"user_id": None, "chunk_ids": []},
    "/v1/graph/neighbors": {"user_id": None, "entity": "anything"},
}


async def test_forbidden_chunk_and_random_uuid_give_byte_identical_bodies(
    env: Env, world: World, api: Api
) -> None:
    forbidden = (await world.chunk_ids(SALARY))[0]
    for persona in ("alice", "dave", "eve", "anonymous", "harry"):
        uid = user_body(env, persona)
        a = await api.post("/v1/citations/verify", {"user_id": uid, "chunk_ids": [str(forbidden)]})
        b = await api.post(
            "/v1/citations/verify", {"user_id": uid, "chunk_ids": [str(uuid.uuid4())]}
        )
        assert a.status_code == b.status_code == 200
        assert a.content == b.content
        assert a.json() == {"allowed": []}
        assert a.headers.get("content-length") == b.headers.get("content-length")


async def test_a_visible_chunk_is_allowed_and_a_mixed_batch_only_returns_the_visible(
    env: Env, world: World, api: Api
) -> None:
    press = str((await world.chunk_ids(PRESS))[0])
    salary = str((await world.chunk_ids(SALARY))[0])
    uid = user_body(env, "alice")
    response = await api.post(
        "/v1/citations/verify", {"user_id": uid, "chunk_ids": [salary, press, str(uuid.uuid4())]}
    )
    assert response.json() == {"allowed": [press]}


async def test_absent_callers_get_the_same_empty_search_response(
    env: Env, world: World, api: Api
) -> None:
    """Unknown, disabled and anonymous (no visible match: nothing in scope) are all empty."""
    nothing = ["no_such_source_type"]
    bodies = {}
    for persona in ("unknown", "pat", "anonymous", "alice"):
        response = await api.search(env, persona, BROAD, source_types=nothing)
        assert response.status_code == 200
        bodies[persona] = response.content
        assert response.json() == {"results": []}
        assert set(response.json()) == {"results"}
    assert len(set(bodies.values())) == 1
    # Unknown and disabled users are empty even with a source scope that has documents.
    for persona in ("unknown", "pat"):
        response = await api.search(env, persona, BROAD, source_types=[world.alias])
        assert response.json() == {"results": []}
        assert response.content == bodies["unknown"]


@pytest.mark.parametrize("persona", ["unknown", "pat", "anonymous"])
async def test_absent_callers_get_empty_citations_and_graph(
    env: Env, world: World, api: Api, persona: str
) -> None:
    uid = user_body(env, persona)
    ids = [str(c) for c in await world.chunk_ids(SALARY)]
    citations = await api.post("/v1/citations/verify", {"user_id": uid, "chunk_ids": ids})
    assert citations.json() == {"allowed": []}
    graph = await api.post("/v1/graph/neighbors", {"user_id": uid, "entity": "nobody"})
    assert graph.json() == {"entities": [], "relations": []}


async def test_hidden_entity_and_missing_entity_look_the_same(
    env: Env, api: Api, planted: Planted
) -> None:
    uid = user_body(env, "alice")
    hidden = await api.post("/v1/graph/neighbors", {"user_id": uid, "entity": planted.board})
    missing = await api.post(
        "/v1/graph/neighbors", {"user_id": uid, "entity": f"No Such Entity {uuid.uuid4()}"}
    )
    assert hidden.status_code == missing.status_code == 200
    assert hidden.content == missing.content
    assert hidden.json() == {"entities": [], "relations": []}


@pytest.mark.parametrize("path", list(ROUTES))
async def test_missing_or_wrong_token_is_401_with_an_empty_body(api: Api, path: str) -> None:
    body = ROUTES[path]
    for token in (None, "wrong-token", ""):
        response = await api.post(path, body, token=token)
        assert response.status_code == 401
        assert response.content == b""
    # A malformed scheme is also rejected without a body.
    response = await api.client.post(path, json=body, headers={"Authorization": api.token})
    assert response.status_code == 401
    assert response.content == b""
