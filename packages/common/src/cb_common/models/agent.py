"""SQLAlchemy models for the `agent` schema (control migrations 0003 and 0004)."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Index, Text, func
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cb_common.models.base import AgentBase

_UUID_PK = sql_text("gen_random_uuid()")


class ConversationTurn(AgentBase):
    """One message in a chat's short-term memory. Rows are per (conversation, user_id): a turn
    recorded while linked is never shown to the anonymous principal of the same chat."""

    __tablename__ = "conversation_turns"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="role"),
        Index("ix_conversation_turns_conversation", "channel", "conversation_ref", "created_at"),
        Index("ix_conversation_turns_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=_UUID_PK
    )
    channel: Mapped[str] = mapped_column(Text)
    conversation_ref: Mapped[str] = mapped_column(Text)
    # FK to control.users (ON DELETE CASCADE) exists in the migration; it is not declared here
    # because control.users lives on another MetaData and the ORM could not resolve it.
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    role: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    cited_chunk_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=sql_text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ProcessedMessage(AgentBase):
    """Inbound message dedupe (InboundChatMessage.dedupe_key)."""

    __tablename__ = "processed_messages"
    __table_args__ = (Index("ix_processed_messages_created_at", "created_at"),)

    dedupe_key: Mapped[str] = mapped_column(Text, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class LinkAttempt(AgentBase):
    """A failed /link attempt, for brute-force throttling. external_hash = sha256 of the
    channel user id."""

    __tablename__ = "link_attempts"
    __table_args__ = (Index("ix_link_attempts_lookup", "channel", "external_hash", "attempted_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=_UUID_PK
    )
    channel: Mapped[str] = mapped_column(Text)
    external_hash: Mapped[str] = mapped_column(Text)
    attempted_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ToolSession(AgentBase):
    """A user's Composio session id. Recreated when the tool config changes (config_hash)."""

    __tablename__ = "tool_sessions"

    # FK to control.users (ON DELETE CASCADE) lives in the migration, as above.
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    session_id: Mapped[str] = mapped_column(Text)
    config_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class PendingAction(AgentBase):
    """A write tool call waiting for the user's Approve / Reject. ``arguments`` is user content:
    cleared once decided, row purged later."""

    __tablename__ = "pending_actions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'executing', 'executed', 'failed', 'rejected', 'expired')",
            name="status",
        ),
        Index("ix_pending_actions_user_status", "user_id", "status"),
        Index("ix_pending_actions_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=_UUID_PK
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    channel: Mapped[str] = mapped_column(Text)
    conversation_ref: Mapped[str] = mapped_column(Text)
    toolkit: Mapped[str] = mapped_column(Text)
    tool_slug: Mapped[str] = mapped_column(Text)
    arguments: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=sql_text("'{}'"))
    status: Mapped[str] = mapped_column(Text, server_default=sql_text("'pending'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]


__all__ = ["ConversationTurn", "LinkAttempt", "PendingAction", "ProcessedMessage", "ToolSession"]
