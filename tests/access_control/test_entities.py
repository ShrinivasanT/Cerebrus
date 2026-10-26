"""The graph is access-controlled too: entities exist only via chunks the caller can see."""

from __future__ import annotations

from sqlalchemy import text

from .acl_support import SUITE_MARKS, Api, Env, Planted, World, user_body

pytestmark = SUITE_MARKS


async def _entity_names(world: World, persona: str, names: list[str]) -> set[str]:
    rows = await world.raw_select(
        persona, "SELECT name FROM brain.entities WHERE name = ANY(:n)", n=names
    )
    return {r[0] for r in rows}


async def test_worker_sees_all_planted_entities(world: World, planted: Planted) -> None:
    async with world.session_factory() as session:
        rows = await session.execute(
            text("SELECT name FROM brain.entities WHERE name = ANY(:n)"),
            {"n": [planted.board, planted.lead, planted.press_a, planted.press_b]},
        )
    assert len(rows.all()) == 4


async def test_rls_hides_salary_only_entities_from_alice_and_shows_them_to_cfo(
    world: World, planted: Planted
) -> None:
    salary_only = [planted.board, planted.lead]
    assert await _entity_names(world, "alice", salary_only) == set()
    assert await _entity_names(world, "cfo", salary_only) == set(salary_only)
    # The public entities are visible to both (positive control).
    public = [planted.press_a, planted.press_b]
    assert await _entity_names(world, "alice", public) == set(public)
    assert await _entity_names(world, "anonymous", public) == set(public)


async def test_rls_hides_mentions_and_edges_of_restricted_chunks(
    world: World, planted: Planted
) -> None:
    chunk_sql = "SELECT count(*) FROM brain.entity_mentions m JOIN brain.entities e ON e.id = m.entity_id WHERE e.name = :n"  # noqa: E501
    edge_sql = "SELECT count(*) FROM brain.edges WHERE relation = 'led_by' AND chunk_id IN (SELECT id FROM brain.chunks)"  # noqa: E501
    assert (await world.raw_select("alice", chunk_sql, n=planted.board))[0][0] == 0
    assert (await world.raw_select("cfo", chunk_sql, n=planted.board))[0][0] == 1
    alice_edges = (await world.raw_select("alice", edge_sql))[0][0]
    cfo_edges = (await world.raw_select("cfo", edge_sql))[0][0]
    assert cfo_edges == alice_edges + 1


async def test_graph_neighbors_hides_salary_entities_from_alice(
    env: Env, api: Api, planted: Planted
) -> None:
    for entity in (planted.board, planted.lead):
        response = await api.post(
            "/v1/graph/neighbors", {"user_id": user_body(env, "alice"), "entity": entity}
        )
        assert response.status_code == 200
        assert response.json() == {"entities": [], "relations": []}
        assert planted.board not in response.text and planted.lead not in response.text


async def test_graph_neighbors_shows_salary_entities_to_cfo(
    env: Env, api: Api, planted: Planted
) -> None:
    response = await api.post(
        "/v1/graph/neighbors", {"user_id": user_body(env, "cfo"), "entity": planted.board}
    )
    assert response.status_code == 200
    body = response.json()
    assert planted.lead in {e["name"] for e in body["entities"]}
    assert any(
        {r["source"], r["target"]} == {planted.board, planted.lead} for r in body["relations"]
    )


async def test_graph_neighbors_works_for_public_entities(
    env: Env, api: Api, planted: Planted
) -> None:
    """Positive control: alice and anonymous do get neighbors from the press kit chunk."""
    for persona in ("alice", "anonymous"):
        response = await api.post(
            "/v1/graph/neighbors",
            {"user_id": user_body(env, persona), "entity": planted.press_a},
        )
        assert planted.press_b in {e["name"] for e in response.json()["entities"]}


async def test_disabled_and_unknown_users_get_no_graph(
    env: Env, api: Api, planted: Planted
) -> None:
    for persona in ("pat", "unknown"):
        response = await api.post(
            "/v1/graph/neighbors",
            {"user_id": user_body(env, persona), "entity": planted.press_a},
        )
        assert response.json() == {"entities": [], "relations": []}
