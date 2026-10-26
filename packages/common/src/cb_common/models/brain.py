"""SQLAlchemy models for the `brain` schema."""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cb_common.models.base import BrainBase

EMBEDDING_DIM = 1536  # text-embedding-3-small


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


def _now() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


class Source(BrainBase):
    __tablename__ = "sources"

    id: Mapped[uuid.UUID] = _uuid_pk()
    type: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = _now()


DOCUMENT_STATUSES = ("pending", "indexed", "skipped", "failed", "deleted")


class Document(BrainBase):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id"),
        CheckConstraint(
            "status IN ('pending', 'indexed', 'skipped', 'failed', 'deleted')", name="status"
        ),
        Index("ix_documents_source_id", "source_id"),
        Index("ix_documents_status", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("brain.sources.id"))
    external_id: Mapped[str] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(Text)
    # Names control.classification_levels.name; no cross-schema FK so the brain schema stays
    # independently migratable and the brain role never needs access to `control`.
    classification_level: Mapped[str] = mapped_column(Text)
    minio_key: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(Text)
    source_updated_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    # Source revision marker; a change means the content may have changed.
    version: Mapped[str | None] = mapped_column(Text)
    parents: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    skip_reason: Mapped[str | None] = mapped_column(Text)
    # Error type and a short safe message only, never document content.
    last_error: Mapped[str | None] = mapped_column(Text)
    # True when the full ACL could not be read and a narrower one was stored (R2).
    acl_partial: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    acl_synced_at: Mapped[datetime | None]
    indexed_at: Mapped[datetime | None]


class DocumentAcl(BrainBase):
    __tablename__ = "document_acl"
    __table_args__ = (
        CheckConstraint(
            "principal_type IN ('user', 'group', 'domain', 'anyone')", name="principal_type"
        ),
        UniqueConstraint(
            "document_id",
            "principal_type",
            "principal_id",
            name="uq_document_acl_document_id_principal",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_document_acl_document_id", "document_id"),
        Index("ix_document_acl_principal", "principal_type", "principal_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("brain.documents.id", ondelete="CASCADE")
    )
    principal_type: Mapped[str] = mapped_column(Text)
    principal_id: Mapped[str | None] = mapped_column(Text)
    # Source role (reader, writer, ...). Every role grants read; kept for audit only.
    role: Mapped[str | None] = mapped_column(Text)


class Chunk(BrainBase):
    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "ordinal"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("brain.documents.id", ondelete="CASCADE")
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', text)", persisted=True)
    )
    token_count: Mapped[int | None] = mapped_column(Integer)
    embedding_model: Mapped[str | None] = mapped_column(Text)


class Entity(BrainBase):
    __tablename__ = "entities"
    __table_args__ = (UniqueConstraint("type", "normalized_name"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    type: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    normalized_name: Mapped[str] = mapped_column(Text)


class Edge(BrainBase):
    __tablename__ = "edges"
    __table_args__ = (
        Index("ix_edges_from_entity_id", "from_entity_id"),
        Index("ix_edges_to_entity_id", "to_entity_id"),
        Index("ix_edges_chunk_id", "chunk_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    from_entity_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("brain.entities.id"))
    to_entity_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("brain.entities.id"))
    relation: Mapped[str] = mapped_column(Text)
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("brain.chunks.id", ondelete="CASCADE")
    )


class EntityMention(BrainBase):
    __tablename__ = "entity_mentions"
    __table_args__ = (Index("ix_entity_mentions_chunk_id", "chunk_id"),)

    entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("brain.entities.id", ondelete="CASCADE"), primary_key=True
    )
    chunk_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("brain.chunks.id", ondelete="CASCADE"), primary_key=True
    )


class PrincipalGroup(BrainBase):
    """Group membership synced from Google groups (TODO(phase-2))."""

    __tablename__ = "principal_groups"
    __table_args__ = (CheckConstraint("member_type IN ('user', 'group')", name="member_type"),)

    group_id: Mapped[str] = mapped_column(Text, primary_key=True)
    member_type: Mapped[str] = mapped_column(Text, primary_key=True)
    member_id: Mapped[str] = mapped_column(Text, primary_key=True)


class SourceSyncState(BrainBase):
    __tablename__ = "source_sync_state"

    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("brain.sources.id", ondelete="CASCADE"), primary_key=True
    )
    # Change-feed cursor (Drive page token). Saved only after the changes are enqueued.
    cursor: Mapped[str | None] = mapped_column(Text)
    last_backfill_at: Mapped[datetime | None]
    last_poll_at: Mapped[datetime | None]
    last_reconcile_at: Mapped[datetime | None]
    last_group_sync_at: Mapped[datetime | None]
    documents_indexed: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    documents_failed: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = _now()


class DriveFolder(BrainBase):
    """Folder ancestry cache used to resolve classification folder rules."""

    __tablename__ = "drive_folders"

    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("brain.sources.id", ondelete="CASCADE"), primary_key=True
    )
    folder_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str | None] = mapped_column(Text)
    parents: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    updated_at: Mapped[datetime] = _now()


class DriveWatchChannel(BrainBase):
    __tablename__ = "drive_watch_channels"
    __table_args__ = (Index("ix_drive_watch_channels_source_id", "source_id"),)

    channel_id: Mapped[str] = mapped_column(Text, primary_key=True)
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("brain.sources.id", ondelete="CASCADE"))
    resource_id: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = _now()


class WebhookReceipt(BrainBase):
    """Push-notification dedupe: one row per (channel, message number)."""

    __tablename__ = "webhook_receipts"
    __table_args__ = (Index("ix_webhook_receipts_received_at", "received_at"),)

    channel_id: Mapped[str] = mapped_column(Text, primary_key=True)
    message_number: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    received_at: Mapped[datetime] = _now()


class DocumentFetcher(BrainBase):
    """Which connected users can read a document of the "User Drives" source (Phase 7). Picks
    the credentials a fetch uses; a document with no fetchers left is deleted."""

    __tablename__ = "document_fetchers"
    __table_args__ = (Index("ix_document_fetchers_user_id", "user_id"),)

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("brain.documents.id", ondelete="CASCADE"), primary_key=True
    )
    # A control.users id; no cross-schema FK (see Document.classification_level).
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    created_at: Mapped[datetime] = _now()


class UserDriveCursor(BrainBase):
    """A connected user's Drive change-feed cursor. A row exists while the user is connected;
    the scheduler polls and reconciles each one."""

    __tablename__ = "user_drive_cursors"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    page_token: Mapped[str | None] = mapped_column(Text)
    last_backfill_at: Mapped[datetime | None]
    last_poll_at: Mapped[datetime | None]
    last_reconcile_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = _now()


__all__ = [
    "DOCUMENT_STATUSES",
    "Chunk",
    "Document",
    "DocumentAcl",
    "DocumentFetcher",
    "DriveFolder",
    "DriveWatchChannel",
    "Edge",
    "Entity",
    "EntityMention",
    "PrincipalGroup",
    "Source",
    "SourceSyncState",
    "UserDriveCursor",
    "WebhookReceipt",
]
