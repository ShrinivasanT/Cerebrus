"""Plan section 9: what each persona may see, through secure_search and through brain-api."""

from __future__ import annotations

import pytest

from .acl_support import (
    BROAD,
    LEVELS,
    NEVER_VISIBLE,
    SUITE_MARKS,
    TARGETED,
    VISIBLE,
    Api,
    Env,
    World,
    external_ids,
)

pytestmark = SUITE_MARKS

PERSONAS = list(VISIBLE)


@pytest.mark.parametrize("persona", PERSONAS)
async def test_broad_query_returns_exactly_the_visible_set(world: World, persona: str) -> None:
    hits = await world.search(persona, BROAD)
    assert {h.external_id for h in hits} == VISIBLE[persona]
    for hit in hits:
        assert hit.source_type == world.alias
        assert hit.level == LEVELS[hit.external_id]
        assert hit.text  # chunk text is returned to authorized callers


@pytest.mark.parametrize("persona", PERSONAS)
async def test_targeted_queries_never_return_forbidden_documents(
    world: World, persona: str
) -> None:
    for external_id, query in TARGETED.items():
        found = {h.external_id for h in await world.search(persona, query)}
        assert found <= VISIBLE[persona], (persona, external_id, found - VISIBLE[persona])


@pytest.mark.parametrize("persona", PERSONAS)
async def test_at_most_three_chunks_per_document_and_limit_respected(
    world: World, persona: str
) -> None:
    hits = await world.search(persona, BROAD, limit=20)
    per_doc: dict[str, int] = {}
    for h in hits:
        per_doc[h.external_id] = per_doc.get(h.external_id, 0) + 1
    assert all(n <= 3 for n in per_doc.values())
    assert len(await world.search(persona, BROAD, limit=1)) <= 1


async def test_no_persona_ever_sees_link_only_vendor_or_skipped_documents(
    world: World,
) -> None:
    seen: set[str] = set()
    for persona in PERSONAS:
        seen |= await world.visible(persona)
    assert not seen & NEVER_VISIBLE


async def test_unknown_user_sees_nothing(world: World) -> None:
    assert await world.search("unknown", BROAD) == []


async def test_empty_query_returns_nothing(world: World) -> None:
    assert await world.search("alice", "   ") == []


# --- the same matrix through brain-api ------------------------------------------------------------


@pytest.mark.parametrize("persona", PERSONAS)
async def test_api_broad_query_returns_exactly_the_visible_set(
    env: Env, world: World, api: Api, persona: str
) -> None:
    response = await api.search(env, persona, BROAD, source_types=[world.alias])
    assert external_ids(response) == VISIBLE[persona]


@pytest.mark.parametrize("persona", PERSONAS)
async def test_api_targeted_queries_never_return_forbidden_documents(
    env: Env, world: World, api: Api, persona: str
) -> None:
    for external_id, query in TARGETED.items():
        response = await api.search(env, persona, query, source_types=[world.alias])
        found = external_ids(response)
        assert found <= VISIBLE[persona], (persona, external_id, found - VISIBLE[persona])


async def test_api_unknown_user_sees_nothing(env: Env, world: World, api: Api) -> None:
    response = await api.search(env, "unknown", BROAD, source_types=[world.alias])
    assert external_ids(response) == set()


async def test_api_and_direct_search_agree(env: Env, world: World, api: Api) -> None:
    for persona in PERSONAS:
        direct = {h.external_id for h in await world.search(persona, BROAD)}
        via_api = external_ids(await api.search(env, persona, BROAD, source_types=[world.alias]))
        assert direct == via_api
