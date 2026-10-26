"""Permission-aware retrieval over the brain (Phase 3). See docs/plans/phase-3-execution.md."""

from brain.access.context import apply_access_context
from brain.access.models import (
    MAX_CHUNKS_PER_DOCUMENT,
    ChunkHit,
    GraphEntity,
    GraphRelation,
    GraphResult,
)
from brain.access.retrieval import graph_neighbors, secure_search, verify_citations

__all__ = [
    "MAX_CHUNKS_PER_DOCUMENT",
    "ChunkHit",
    "GraphEntity",
    "GraphRelation",
    "GraphResult",
    "apply_access_context",
    "graph_neighbors",
    "secure_search",
    "verify_citations",
]
