"""Permission-aware retrieval: hybrid search, citation checks and graph lookups.

Every function requires an AccessContext and a session connected as ``brain_search``; there is
no default and no "system" mode (R1, R3). Two layers enforce access: explicit SQL predicates here
(arrays passed as bind parameters, so the SQL is safe even without RLS) and RLS on the brain
tables (migration 0003).

Nothing here logs or returns anything about content the caller cannot see (R5).
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from brain.access.context import apply_access_context
from brain.access.models import (
    MAX_CHUNKS_PER_DOCUMENT,
    ChunkHit,
    GraphEntity,
    GraphRelation,
    GraphResult,
)
from brain.embedding import Embedder
from brain.extraction import normalize_entity_name
from brain.search import CANDIDATES, RRF_K, vector_literal
from cb_policy import AccessContext

# Access predicates, repeated verbatim wherever a chunk row is read. Aliases: c = chunks,
# d = documents, s = sources.
_VISIBLE = """
    d.status = 'indexed' AND d.deleted_at IS NULL
    AND s.enabled
    AND s.type || ':' || d.classification_level = ANY (CAST(:grants AS text[]))
    AND EXISTS (
        SELECT 1 FROM brain.document_acl a
        WHERE a.document_id = d.id
          AND a.principal_type || ':' || coalesce(a.principal_id, '')
              = ANY (CAST(:principals AS text[]))
    )
"""
_SOURCE_FILTER = (
    "(CAST(:source_types AS text[]) IS NULL OR s.type = ANY (CAST(:source_types AS text[])))"
)

_SEARCH_SQL = text(
    f"""
    WITH vec AS (
        SELECT c.id,
               row_number() OVER (
                   ORDER BY c.embedding <=> CAST(CAST(:qvec AS text) AS vector)
               ) AS rnk
        FROM brain.chunks c
        JOIN brain.documents d ON d.id = c.document_id
        JOIN brain.sources s ON s.id = d.source_id
        WHERE {_VISIBLE} AND {_SOURCE_FILTER}
          AND c.embedding IS NOT NULL
        ORDER BY c.embedding <=> CAST(CAST(:qvec AS text) AS vector)
        LIMIT :candidates
    ),
    fts AS (
        SELECT c.id,
               row_number() OVER (
                   ORDER BY ts_rank(c.tsv, websearch_to_tsquery('english', :q)) DESC
               ) AS rnk
        FROM brain.chunks c
        JOIN brain.documents d ON d.id = c.document_id
        JOIN brain.sources s ON s.id = d.source_id
        WHERE {_VISIBLE} AND {_SOURCE_FILTER}
          AND c.tsv @@ websearch_to_tsquery('english', :q)
        ORDER BY ts_rank(c.tsv, websearch_to_tsquery('english', :q)) DESC
        LIMIT :candidates
    ),
    fused AS (
        SELECT id, sum(1.0 / (:k + rnk)) AS score
        FROM (SELECT * FROM vec UNION ALL SELECT * FROM fts) ranked
        GROUP BY id
    ),
    capped AS (
        SELECT f.id, f.score, c.document_id,
               row_number() OVER (
                   PARTITION BY c.document_id ORDER BY f.score DESC, c.ordinal
               ) AS per_doc
        FROM fused f
        JOIN brain.chunks c ON c.id = f.id
    )
    SELECT c.id, d.id, d.external_id, d.title, d.url, s.type, d.classification_level,
           c.text, cap.score
    FROM capped cap
    JOIN brain.chunks c ON c.id = cap.id
    JOIN brain.documents d ON d.id = c.document_id
    JOIN brain.sources s ON s.id = d.source_id
    WHERE cap.per_doc <= :per_doc
    ORDER BY cap.score DESC, c.id
    LIMIT :limit
    """
)

_VERIFY_SQL = text(
    f"""
    SELECT c.id
    FROM brain.chunks c
    JOIN brain.documents d ON d.id = c.document_id
    JOIN brain.sources s ON s.id = d.source_id
    WHERE c.id = ANY (CAST(:ids AS uuid[])) AND {_VISIBLE}
    """
)

# Edges through visible chunks (explicit predicates + RLS). The far-side entity must also be
# mentioned in a visible chunk.
_GRAPH_SQL = text(
    f"""
    WITH me AS (
        SELECT e.id FROM brain.entities e
        WHERE e.normalized_name = :name
          AND EXISTS (
              SELECT 1 FROM brain.entity_mentions m
              JOIN brain.chunks c ON c.id = m.chunk_id
              JOIN brain.documents d ON d.id = c.document_id
              JOIN brain.sources s ON s.id = d.source_id
              WHERE m.entity_id = e.id AND {_VISIBLE}
          )
    ),
    vis_edges AS (
        SELECT ed.from_entity_id, ed.to_entity_id, ed.relation
        FROM brain.edges ed
        JOIN brain.chunks c ON c.id = ed.chunk_id
        JOIN brain.documents d ON d.id = c.document_id
        JOIN brain.sources s ON s.id = d.source_id
        WHERE ({_VISIBLE})
          AND (ed.from_entity_id IN (SELECT id FROM me) OR ed.to_entity_id IN (SELECT id FROM me))
    )
    SELECT fe.name, fe.type, te.name, te.type, ve.relation
    FROM vis_edges ve
    JOIN brain.entities fe ON fe.id = ve.from_entity_id
    JOIN brain.entities te ON te.id = ve.to_entity_id
    WHERE EXISTS (
              SELECT 1 FROM brain.entity_mentions m
              JOIN brain.chunks c ON c.id = m.chunk_id
              JOIN brain.documents d ON d.id = c.document_id
              JOIN brain.sources s ON s.id = d.source_id
              WHERE m.entity_id = fe.id AND {_VISIBLE})
      AND EXISTS (
              SELECT 1 FROM brain.entity_mentions m
              JOIN brain.chunks c ON c.id = m.chunk_id
              JOIN brain.documents d ON d.id = c.document_id
              JOIN brain.sources s ON s.id = d.source_id
              WHERE m.entity_id = te.id AND {_VISIBLE})
    ORDER BY fe.name, ve.relation, te.name
    LIMIT :limit
    """
)


def _access_params(ctx: AccessContext) -> dict[str, object]:
    return {"principals": ctx.principal_keys(), "grants": ctx.grant_keys()}


async def secure_search(
    session: AsyncSession,
    embedder: Embedder,
    ctx: AccessContext,
    query: str,
    *,
    source_types: Sequence[str] | None = None,
    limit: int = 8,
) -> list[ChunkHit]:
    query = query.strip()
    if ctx.is_empty or not query or limit < 1:
        return []
    (vector,) = await embedder.embed([query])
    await apply_access_context(session, ctx)
    await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
    await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
    rows = await session.execute(
        _SEARCH_SQL,
        {
            **_access_params(ctx),
            "qvec": vector_literal(vector),
            "q": query,
            "source_types": list(source_types) if source_types is not None else None,
            "candidates": CANDIDATES,
            "k": RRF_K,
            "per_doc": MAX_CHUNKS_PER_DOCUMENT,
            "limit": limit,
        },
    )
    return [
        ChunkHit(
            chunk_id=r[0],
            document_id=r[1],
            external_id=r[2],
            title=r[3],
            url=r[4],
            source_type=r[5],
            level=r[6],
            text=r[7],
            score=float(r[8]),
        )
        for r in rows.all()
    ]


async def verify_citations(
    session: AsyncSession, ctx: AccessContext, chunk_ids: Sequence[UUID]
) -> set[UUID]:
    """The subset of ``chunk_ids`` the caller may see; forbidden and unknown ids look alike."""
    await apply_access_context(session, ctx)
    if ctx.is_empty or not chunk_ids:
        return set()
    rows = await session.execute(
        _VERIFY_SQL, {**_access_params(ctx), "ids": [str(i) for i in set(chunk_ids)]}
    )
    return {r[0] for r in rows.all()}


async def graph_neighbors(
    session: AsyncSession, ctx: AccessContext, entity: str, *, limit: int = 20
) -> GraphResult:
    await apply_access_context(session, ctx)
    name = normalize_entity_name(entity)
    if ctx.is_empty or not name or limit < 1:
        return GraphResult(entities=[], relations=[])
    rows = await session.execute(_GRAPH_SQL, {**_access_params(ctx), "name": name, "limit": limit})
    entities: dict[tuple[str, str], GraphEntity] = {}
    relations: list[GraphRelation] = []
    for from_name, from_type, to_name, to_type, relation in rows.all():
        relations.append(GraphRelation(source=from_name, target=to_name, relation=relation))
        for n, t in ((from_name, from_type), (to_name, to_type)):
            if normalize_entity_name(n) != name:
                entities.setdefault((n, t), GraphEntity(name=n, type=t))
    return GraphResult(entities=list(entities.values()), relations=relations)
