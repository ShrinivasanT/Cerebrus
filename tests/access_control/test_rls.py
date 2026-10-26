"""Row-level security on its own: the database enforces the context even without the SQL filters."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from cb_common.db import create_engine

from .acl_support import SUITE_MARKS, VISIBLE, Env, Planted, World

pytestmark = SUITE_MARKS

BRAIN_TABLES = ["documents", "chunks", "document_acl", "entities", "entity_mentions", "edges"]


@pytest.mark.parametrize("table", BRAIN_TABLES)
async def test_brain_search_without_settings_sees_no_rows(
    env: Env, world: World, planted: Planted, table: str
) -> None:
    # The worker proves the table has rows, so "0 rows" means RLS, not an empty table.
    async with world.session_factory() as session:
        total = (await session.execute(text(f"SELECT count(*) FROM brain.{table}"))).scalar_one()
    assert total > 0
    async with env.search_factory() as session, session.begin():
        seen = (await session.execute(text(f"SELECT count(*) FROM brain.{table}"))).scalar_one()
    assert seen == 0


@pytest.mark.parametrize("persona", ["alice", "bob", "harry", "cfo", "eve", "pat", "anonymous"])
async def test_raw_select_with_a_context_equals_that_personas_set(
    world: World, persona: str
) -> None:
    docs = await world.raw_select(
        persona,
        "SELECT external_id FROM brain.documents WHERE source_id = :s",
        s=world.source_id,
    )
    assert {r[0] for r in docs} == VISIBLE[persona]

    all_ids = await world.doc_ids()
    expected_docs = {all_ids[e] for e in VISIBLE[persona]}
    chunks = await world.raw_select(
        persona,
        "SELECT DISTINCT document_id FROM brain.chunks WHERE document_id = ANY(:ids)",
        ids=list(all_ids.values()),
    )
    assert {r[0] for r in chunks} == expected_docs

    # A persona's ACL view never reveals other principals: every visible row is its own.
    keys = set((await world.context(persona)).principal_keys())
    rows = await world.raw_select(
        persona,
        "SELECT principal_type || ':' || coalesce(principal_id, '') FROM brain.document_acl "
        "WHERE document_id = ANY(:ids)",
        ids=list(all_ids.values()),
    )
    assert {r[0] for r in rows} <= keys


async def test_brain_worker_sees_everything(world: World) -> None:
    statuses = await world.statuses()
    assert len(statuses) == 9  # 7 indexed + 2 skipped
    async with world.session_factory() as session:
        chunk_docs = (
            await session.execute(
                text(
                    "SELECT count(DISTINCT document_id) FROM brain.chunks "
                    "WHERE document_id = ANY(:ids)"
                ),
                {"ids": list((await world.doc_ids()).values())},
            )
        ).scalar_one()
    assert chunk_docs == 7


async def test_control_plane_is_denied_on_chunks() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    engine = create_engine(url)
    try:
        for table in ("chunks", "documents", "document_acl"):
            async with engine.connect() as conn:
                with pytest.raises(DBAPIError, match="permission denied"):
                    await conn.execute(text(f"SELECT count(*) FROM brain.{table}"))
    finally:
        await engine.dispose()


async def test_brain_search_cannot_write(env: Env, world: World) -> None:
    async with env.search_factory() as session:
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(
                text("UPDATE brain.documents SET title = 'x' WHERE source_id = :s"),
                {"s": world.source_id},
            )
