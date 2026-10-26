"""Fixtures for the access-control suite (integration; skips without the TEST_* database URLs).

Needs ``TEST_BRAIN_DATABASE_URL`` (brain_worker), ``TEST_BRAIN_SEARCH_DATABASE_URL``
(brain_search) and ``TEST_SUPERUSER_DATABASE_URL`` (creates and removes personas and policies).

Isolation design
================
The demo source is ``google_drive`` and policies key on ``source_type``. If the suite created
persona policies under ``google_drive`` it would mix with, and could be changed by, the user's
real policies and real "Demo Drive" documents. So every *world* uses a throwaway alias:

* a subclass of ``GoogleDriveConnector`` registered under ``google_drive_acltest_<run>``; the test
  source row has that type, so ``sources.type`` (what RLS and policies see) is the alias;
* the four persona policies (member -> internal, HR -> confidential, Finance -> restricted,
  everyone -> public) are created for the alias type only, and deleted afterwards. The user's
  real policies and documents are never read or written (searches pass ``source_types=[alias]``,
  so even real ``google_drive`` documents a persona can see never enter an assertion);
* the manifest is copied to a temp dir with the groups renamed to ``eng-<run>@demo.test`` etc.,
  so ``brain.principal_groups`` rows are private to the world too (group sync deletes and
  rewrites rows per group id; this keeps it off real data and off other worlds);
* personas keep their fixed emails (the manifest ACLs name them). An existing user with the
  right email is reused untouched (and never deleted); a mismatching one fails the run loudly
  rather than being modified. Missing users, departments and the member role are created as
  superuser and removed at the end; only those.

``world`` is session-scoped (the matrix, RLS, leak and R5 tests only read it). The live-change
tests build their own short-lived worlds because they mutate Drive and group state.
All tests share one session event loop (``SUITE_MARKS``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest_asyncio

from brain.extraction import (
    ExtractedEntity,
    ExtractedRelation,
    ExtractionResult,
    store_extractions,
)

from .acl_support import (
    PRESS,
    SALARY,
    Api,
    Env,
    Planted,
    World,
    build_world,
    make_api,
    make_env,
)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def env() -> AsyncIterator[Env]:
    environment = await make_env()
    try:
        yield environment
    finally:
        await environment.close()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def world(env: Env) -> AsyncIterator[World]:
    w = await build_world(env)
    try:
        yield w
    finally:
        await w.close()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def api(env: Env, world: World) -> AsyncIterator[Api]:
    # `world` is requested so the corpus exists before any request is made.
    client = make_api(env)
    try:
        yield client
    finally:
        await client.client.aclose()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def planted(world: World) -> Planted:
    """Insert entities as brain_worker, via the Phase 2 storage function."""
    tag = world.suffix
    names = Planted(
        board=f"Zqx Payroll Board {tag}",
        lead=f"Zqx Payroll Lead {tag}",
        press_a=f"Zqx Press Office {tag}",
        press_b=f"Zqx Press Officer {tag}",
    )
    salary_chunk = (await world.chunk_ids(SALARY))[0]
    press_chunk = (await world.chunk_ids(PRESS))[0]
    results = [
        ExtractionResult(
            entities=[
                ExtractedEntity(name=names.board, type="org"),
                ExtractedEntity(name=names.lead, type="person"),
            ],
            relations=[ExtractedRelation(source=names.board, target=names.lead, relation="led_by")],
        ),
        ExtractionResult(
            entities=[
                ExtractedEntity(name=names.press_a, type="org"),
                ExtractedEntity(name=names.press_b, type="person"),
            ],
            relations=[
                ExtractedRelation(source=names.press_a, target=names.press_b, relation="led_by")
            ],
        ),
    ]
    async with world.session_factory() as session, session.begin():
        await store_extractions(session, [salary_chunk, press_chunk], results)
    # World cleanup deletes the entities (their mentions and edges go with the chunks).
    world.entity_names.extend([names.board, names.lead, names.press_a, names.press_b])
    return names


@pytest_asyncio.fixture(loop_scope="session")
async def live_world(env: Env) -> AsyncIterator[World]:
    """A fresh world per test, for tests that mutate Drive, groups or source config."""
    w = await build_world(env)
    try:
        yield w
    finally:
        await w.close()
