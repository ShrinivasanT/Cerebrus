"""Permission-aware retrieval over the brain. See docs/guide/access-control.html."""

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
