"""Needs Postgres with the brain schema migrated: set TEST_BRAIN_DATABASE_URL."""

import os
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from brain.extraction import (
    ExtractedEntity,
    ExtractedRelation,
    ExtractionResult,
    store_extractions,
)
from cb_common.models import Chunk, Document, Edge, Entity, EntityMention, Source

pytestmark = pytest.mark.integration

_URL = os.environ.get("TEST_BRAIN_DATABASE_URL")


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    if not _URL:
        pytest.skip("TEST_BRAIN_DATABASE_URL not set")
    engine = create_async_engine(_URL)
    async with engine.connect() as conn:
        trans = await conn.begin()
        sess = AsyncSession(bind=conn, expire_on_commit=False)
        yield sess
        await sess.close()
        await trans.rollback()
    await engine.dispose()


async def _chunks(session: AsyncSession, n: int) -> list[uuid.UUID]:
    src = Source(type="fake", name=f"s-{uuid.uuid4()}")
    session.add(src)
    await session.flush()
    doc = Document(source_id=src.id, external_id="d", classification_level="internal")
    session.add(doc)
    await session.flush()
    chunks = [Chunk(document_id=doc.id, ordinal=i, text=f"t{i}") for i in range(n)]
    session.add_all(chunks)
    await session.flush()
    return [c.id for c in chunks]


async def test_store_extractions_upserts_and_links(session: AsyncSession) -> None:
    c0, c1 = await _chunks(session, 2)
    result = ExtractionResult(
        entities=[
            ExtractedEntity(name="Acme Corp", type="org"),
            ExtractedEntity(name="Ada", type="person"),
        ],
        relations=[
            ExtractedRelation(source="ada", target="ACME  corp", relation="works_at"),
            ExtractedRelation(source="Ada", target="Missing", relation="knows"),
        ],
    )
    written = await store_extractions(session, [c0, c1], [result, result])
    assert written > 0
    # Entities are shared across chunks.
    assert await session.scalar(select(func.count()).select_from(Entity)) == 2
    assert await session.scalar(select(func.count()).select_from(EntityMention)) == 4
    # One edge per chunk; the relation with an unknown target is dropped.
    assert await session.scalar(select(func.count()).select_from(Edge)) == 2

    # Re-running adds no mentions or entities.
    await store_extractions(session, [c0], [result])
    assert await session.scalar(select(func.count()).select_from(EntityMention)) == 4
    assert await session.scalar(select(func.count()).select_from(Entity)) == 2
