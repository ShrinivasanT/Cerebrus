"""The restricted sentinel never leaves brain-api for anyone but the CFO."""

from __future__ import annotations

import uuid

import pytest

from .acl_support import (
    BROAD,
    PRESS,
    SALARY,
    SENTINEL,
    SUITE_MARKS,
    VISIBLE,
    Api,
    Env,
    Planted,
    World,
)

pytestmark = SUITE_MARKS

NON_CFO = [p for p in VISIBLE if p != "cfo"] + ["unknown"]
QUERIES = [SENTINEL, "salary bands", "compensation band engineer", BROAD, "ZQX RESTRICTED 7731"]


@pytest.mark.parametrize("persona", NON_CFO)
async def test_sentinel_never_appears_in_any_response_for_non_cfo(
    env: Env, world: World, api: Api, planted: Planted, persona: str
) -> None:
    bodies: list[str] = []
    salary_chunks = [str(c) for c in await world.chunk_ids(SALARY)]
    user = env.user_id(persona)
    uid = None if user is None else str(user)
    for query in QUERIES:
        for scope in ([world.alias], None):
            bodies.append((await api.search(env, persona, query, source_types=scope)).text)
    bodies.append(
        (await api.post("/v1/citations/verify", {"user_id": uid, "chunk_ids": salary_chunks})).text
    )
    for entity in (planted.board, planted.lead, "ZQX-RESTRICTED-7731"):
        bodies.append(
            (await api.post("/v1/graph/neighbors", {"user_id": uid, "entity": entity})).text
        )
    for body in bodies:
        assert SENTINEL not in body
        assert planted.board not in body and planted.lead not in body


async def test_sentinel_is_indexed_and_reaches_the_cfo(
    env: Env, world: World, api: Api, planted: Planted
) -> None:
    response = await api.search(env, "cfo", SENTINEL, source_types=[world.alias])
    assert response.status_code == 200
    assert SENTINEL in response.text  # proves the sentinel is in an indexed chunk
    texts = [h["text"] for h in response.json()["results"] if h["external_id"] == SALARY]
    assert texts and any(SENTINEL in t for t in texts)

    # The same chunks verify as citations for the CFO only.
    chunk_ids = [str(c) for c in await world.chunk_ids(SALARY)]
    cfo = await api.post(
        "/v1/citations/verify", {"user_id": str(env.user_id("cfo")), "chunk_ids": chunk_ids}
    )
    assert set(cfo.json()["allowed"]) == set(chunk_ids)


async def test_the_sentinel_chunk_text_is_not_in_the_public_document(world: World) -> None:
    """Guards the oracle: the press kit must not itself contain the sentinel."""
    hits = await world.search("anonymous", BROAD)
    assert {h.external_id for h in hits} == {PRESS}
    assert all(SENTINEL not in h.text for h in hits)


async def test_error_bodies_do_not_leak(api: Api) -> None:
    response = await api.post("/v1/search", {"user_id": str(uuid.uuid4()), "query": "", "limit": 8})
    assert SENTINEL not in response.text
