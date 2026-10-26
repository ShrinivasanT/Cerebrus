"""SQLAlchemy models for the `control` schema."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cb_common.models.base import ControlBase

_UUID_PK = text("gen_random_uuid()")


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=_UUID_PK)


def _now() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


class User(ControlBase):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'active', 'disabled')", name="status"),
        CheckConstraint("auth_provider IN ('password', 'google')", name="auth_provider"),
        Index("ix_users_approved_by", "approved_by"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    name: Mapped[str | None] = mapped_column(Text)
    password_hash: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    auth_provider: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("control.users.id"))
    approved_at: Mapped[datetime | None]
    # Phase 7: set when the user finishes (or skips) the onboarding wizard.
    onboarded_at: Mapped[datetime | None]


class Role(ControlBase):
    __tablename__ = "roles"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, unique=True)
    description: Mapped[str | None] = mapped_column(Text)


class UserRole(ControlBase):
    __tablename__ = "user_roles"
    __table_args__ = (Index("ix_user_roles_role_id", "role_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("control.users.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("control.roles.id", ondelete="CASCADE"), primary_key=True
    )


class Department(ControlBase):
    __tablename__ = "departments"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, unique=True)


class UserDepartment(ControlBase):
    __tablename__ = "user_departments"
    __table_args__ = (Index("ix_user_departments_department_id", "department_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("control.users.id", ondelete="CASCADE"), primary_key=True
    )
    department_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("control.departments.id", ondelete="CASCADE"), primary_key=True
    )


class ClassificationLevel(ControlBase):
    __tablename__ = "classification_levels"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    rank: Mapped[int] = mapped_column(Integer, unique=True)


class Identity(ControlBase):
    __tablename__ = "identities"
    __table_args__ = (
        UniqueConstraint("provider", "external_id"),
        Index("ix_identities_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("control.users.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()


class LinkCode(ControlBase):
    """One-time code linking a chat account to a user. Only the sha256 is stored
    (cb_common.linking.hash_link_code); redeemed via control.redeem_link_code()."""

    __tablename__ = "link_codes"
    __table_args__ = (
        UniqueConstraint("code_hash"),
        CheckConstraint("code_hash ~ '^[0-9a-f]{64}$'", name="code_hash"),
        Index("ix_link_codes_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("control.users.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(Text)
    code_hash: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _now()


class Secret(ControlBase):
    """Encrypted secret. Only ciphertext is stored; there is deliberately no plaintext column."""

    __tablename__ = "secrets"
    __table_args__ = (Index("ix_secrets_created_by", "created_by"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, unique=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    nonce: Mapped[bytes] = mapped_column(LargeBinary)
    key_version: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("control.users.id"))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class Policy(ControlBase):
    __tablename__ = "policies"
    __table_args__ = (
        # R2: automation only tightens access. Only 'allow' for now; deny/widen come later.
        CheckConstraint("effect = 'allow'", name="effect"),
        Index("ix_policies_role_id", "role_id"),
        Index("ix_policies_department_id", "department_id"),
        Index("ix_policies_max_level", "max_level"),
        Index("ix_policies_created_by", "created_by"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    source_type: Mapped[str] = mapped_column(Text)
    role_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("control.roles.id"))
    department_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("control.departments.id"))
    max_level: Mapped[str] = mapped_column(ForeignKey("control.classification_levels.name"))
    effect: Mapped[str] = mapped_column(Text, server_default="allow")
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("control.users.id"))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class RefreshToken(ControlBase):
    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_user_id", "user_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("control.users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _now()


class AuditLog(ControlBase):
    """Append-only: the control_plane role has UPDATE and DELETE revoked by migration."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_actor_user_id", "actor_user_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("control.users.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str | None] = mapped_column(Text)
    target_id: Mapped[str | None] = mapped_column(Text)
    # `metadata` is reserved on declarative models, hence the attribute name `meta`.
    meta: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = _now()


class Setting(ControlBase):
    """A dashboard setting's non-secret value (secrets live in Secret as ``config.<key>``).
    Keys and validation: cb_common.config_keys. Control migration 0005."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("control.users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = _now()


class ConfigRevision(ControlBase):
    """Single row (id = 1). Bumped in the same transaction as any setting or config secret."""

    __tablename__ = "config_revision"

    id: Mapped[int] = mapped_column(primary_key=True, server_default=text("1"))
    revision: Mapped[int] = mapped_column(server_default=text("0"))
    updated_at: Mapped[datetime] = _now()


class ServiceStatus(ControlBase):
    """Last revision each polling service reported applying."""

    __tablename__ = "service_status"

    service: Mapped[str] = mapped_column(Text, primary_key=True)
    revision: Mapped[int]
    ok: Mapped[bool]
    error_code: Mapped[str | None] = mapped_column(Text)
    reported_at: Mapped[datetime] = _now()


class ToolPolicy(ControlBase):
    """Who may use a Composio toolkit. A toolkit with no rows: every linked, active user
    (read+write). With rows: only matching users; 'write' implies read."""

    __tablename__ = "tool_policies"
    __table_args__ = (Index("ix_tool_policies_toolkit", "toolkit"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    toolkit: Mapped[str] = mapped_column(Text)
    role_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("control.roles.id"))
    department_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("control.departments.id"))
    access: Mapped[str] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("control.users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _now()


class UserDriveConnection(ControlBase):
    """A user's own Google Drive connection (Phase 7). The refresh token is a vault secret
    ``user.<user_id>.drive_token``; this row never holds it. Control migration 0006."""

    __tablename__ = "user_drive_connections"
    __table_args__ = (
        CheckConstraint("status IN ('connected', 'error', 'revoked')", name="status"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("control.users.id", ondelete="CASCADE"), primary_key=True
    )
    google_email: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="connected")
    # Short error code only (e.g. ``auth_failed``), never a provider message.
    last_error: Mapped[str | None] = mapped_column(Text)
    connected_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


__all__ = [
    "AuditLog",
    "ClassificationLevel",
    "ConfigRevision",
    "Department",
    "Identity",
    "LinkCode",
    "Policy",
    "RefreshToken",
    "Role",
    "Secret",
    "ServiceStatus",
    "Setting",
    "ToolPolicy",
    "User",
    "UserDepartment",
    "UserDriveConnection",
    "UserRole",
]
