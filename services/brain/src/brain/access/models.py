"""Result types of permission-aware retrieval. Only ever built from rows the caller may see."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

MAX_CHUNKS_PER_DOCUMENT = 3


class ChunkHit(BaseModel):
    chunk_id: UUID
    document_id: UUID
    external_id: str
    title: str | None
    url: str | None
    source_type: str
    level: str
    text: str
    score: float


class GraphEntity(BaseModel):
    name: str
    type: str


class GraphRelation(BaseModel):
    source: str
    target: str
    relation: str


class GraphResult(BaseModel):
    entities: list[GraphEntity]
    relations: list[GraphRelation]
