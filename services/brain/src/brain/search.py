"""Debug search over the indexed chunks (CLI only).

Hybrid retrieval: vector cosine distance (top 50 chunks) and Postgres full text ``ts_rank``
(top 50 chunks), fused with reciprocal rank fusion (k = 60), then reduced to the best chunk per
document. Results carry the document id, title and score, never chunk text.

This function does NOT enforce access control: it sees every indexed document regardless of its
ACL or classification. It is a debug tool for the ``brain_worker`` role and the operator CLI only
and must never be exposed over HTTP. User-facing search is ``brain.access.secure_search``, which
enforces ACL and admin policy (R1, R3).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from brain.embedding import Embedder

CANDIDATES = 50
RRF_K = 60

_SQL = text(
    """
    WITH vec AS (
        SELECT c.id, c.document_id,
               row_number() OVER (
                   ORDER BY c.embedding <=> CAST(CAST(:qvec AS text) AS vector)
               ) AS rnk
        FROM brain.chunks c
        JOIN brain.documents d ON d.id = c.document_id
        WHERE d.status = 'indexed' AND d.deleted_at IS NULL
          AND c.embedding IS NOT NULL
          AND (CAST(:source_id AS uuid) IS NULL OR d.source_id = CAST(:source_id AS uuid))
        ORDER BY c.embedding <=> CAST(CAST(:qvec AS text) AS vector)
        LIMIT :candidates
    ),
    fts AS (
        SELECT c.id, c.document_id,
               row_number() OVER (
                   ORDER BY ts_rank(c.tsv, websearch_to_tsquery('english', :q)) DESC
               ) AS rnk
        FROM brain.chunks c
        JOIN brain.documents d ON d.id = c.document_id
        WHERE d.status = 'indexed' AND d.deleted_at IS NULL
          AND c.tsv @@ websearch_to_tsquery('english', :q)
          AND (CAST(:source_id AS uuid) IS NULL OR d.source_id = CAST(:source_id AS uuid))
        ORDER BY ts_rank(c.tsv, websearch_to_tsquery('english', :q)) DESC
        LIMIT :candidates
    ),
    fused AS (
        SELECT id, document_id, sum(1.0 / (:k + rnk)) AS score
        FROM (SELECT * FROM vec UNION ALL SELECT * FROM fts) ranked
        GROUP BY id, document_id
    ),
    best AS (
        SELECT document_id, max(score) AS score FROM fused GROUP BY document_id
    )
    SELECT d.external_id, d.title, b.score
    FROM best b
    JOIN brain.documents d ON d.id = b.document_id
    ORDER BY b.score DESC, d.external_id
    LIMIT :limit
    """
)


@dataclass(frozen=True)
class SearchHit:
    external_id: str
    title: str | None
    score: float


def vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{x:.8g}" for x in vector) + "]"


async def search_debug(
    session: AsyncSession,
    embedder: Embedder,
    query: str,
    *,
    source_id: uuid.UUID | None = None,
    limit: int = 10,
) -> list[SearchHit]:
    """Top documents for ``query`` (best chunk per document), without any text."""
    query = query.strip()
    if not query or limit < 1:
        return []
    (vector,) = await embedder.embed([query])
    rows = await session.execute(
        _SQL,
        {
            "qvec": vector_literal(vector),
            "q": query,
            "source_id": str(source_id) if source_id else None,
            "candidates": CANDIDATES,
            "k": RRF_K,
            "limit": limit,
        },
    )
    return [SearchHit(external_id=r[0], title=r[1], score=float(r[2])) for r in rows.all()]
