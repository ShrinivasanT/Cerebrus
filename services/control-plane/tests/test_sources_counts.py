"""SourceOut.document_counts from brain.source_document_counts()."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cb_common.models import Document, Source

pytestmark = pytest.mark.integration


@pytest.fixture
async def source_id(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    brain_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[str]:
    resp = await client.post(
        "/admin/sources",
        json={"type": "fake", "name": "pytest-counts", "config": {"default_level": "internal"}},
        headers=admin_headers,
    )
    assert resp.status_code == 201
    assert resp.json()["document_counts"] == {}
    sid = resp.json()["id"]
    yield sid
    async with brain_session_factory() as session:
        await session.execute(delete(Document).where(Document.source_id == uuid.UUID(sid)))
        await session.execute(delete(Source).where(Source.id == uuid.UUID(sid)))
        await session.commit()


async def test_counts_by_status(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    brain_session_factory: async_sessionmaker[AsyncSession],
    source_id: str,
) -> None:
    async with brain_session_factory() as session:
        for i, status in enumerate(["indexed", "indexed", "failed"]):
            session.add(
                Document(
                    source_id=uuid.UUID(source_id),
                    external_id=f"d{i}",
                    classification_level="internal",
                    status=status,
                )
            )
        await session.commit()
    one = (await client.get(f"/admin/sources/{source_id}", headers=admin_headers)).json()
    assert one["document_counts"] == {"indexed": 2, "failed": 1}
    listed = (await client.get("/admin/sources", headers=admin_headers)).json()
    assert (
        next(s for s in listed if s["id"] == source_id)["document_counts"] == one["document_counts"]
    )
