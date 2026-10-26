"""Unit tests for the SQLAlchemy model metadata (no database needed)."""

from sqlalchemy import CheckConstraint, Computed

from cb_common.models import AgentBase, BrainBase, Chunk, ControlBase, ObsBase, User

CONTROL_TABLES = {
    "users",
    "roles",
    "user_roles",
    "departments",
    "user_departments",
    "classification_levels",
    "identities",
    "secrets",
    "policies",
    "refresh_tokens",
    "audit_log",
    "link_codes",
    "settings",
    "config_revision",
    "service_status",
    "tool_policies",
    "user_drive_connections",
}
AGENT_TABLES = {
    "conversation_turns",
    "processed_messages",
    "link_attempts",
    "tool_sessions",
    "pending_actions",
}
BRAIN_TABLES = {
    "sources",
    "documents",
    "document_acl",
    "chunks",
    "entities",
    "edges",
    "entity_mentions",
    "principal_groups",
    "source_sync_state",
    "drive_folders",
    "drive_watch_channels",
    "webhook_receipts",
    "document_fetchers",
    "user_drive_cursors",
}


def test_control_tables_and_schema() -> None:
    assert {t.name for t in ControlBase.metadata.tables.values()} == CONTROL_TABLES
    assert {t.schema for t in ControlBase.metadata.tables.values()} == {"control"}


def test_agent_tables_and_schema() -> None:
    assert {t.name for t in AgentBase.metadata.tables.values()} == AGENT_TABLES
    assert {t.schema for t in AgentBase.metadata.tables.values()} == {"agent"}


def test_obs_tables_and_schema() -> None:
    assert {t.name for t in ObsBase.metadata.tables.values()} == {"trace_spans"}
    assert {t.schema for t in ObsBase.metadata.tables.values()} == {"obs"}


def test_brain_tables_and_schema() -> None:
    assert {t.name for t in BrainBase.metadata.tables.values()} == BRAIN_TABLES
    assert {t.schema for t in BrainBase.metadata.tables.values()} == {"brain"}


def test_secrets_have_no_plaintext_column() -> None:
    cols = {c.name for c in ControlBase.metadata.tables["control.secrets"].columns}
    assert {"ciphertext", "nonce", "key_version"} <= cols
    assert not {"plaintext", "value", "secret"} & cols


def test_audit_log_metadata_column_mapped_as_meta() -> None:
    table = ControlBase.metadata.tables["control.audit_log"]
    assert "metadata" in table.columns


def test_chunks_tsv_is_generated_and_embedding_is_1536() -> None:
    table = BrainBase.metadata.tables["brain.chunks"]
    assert isinstance(table.columns["tsv"].computed, Computed)
    assert table.columns["embedding"].type.dim == 1536  # type: ignore[attr-defined]
    assert Chunk.__tablename__ == "chunks"


def test_timestamps_are_timezone_aware() -> None:
    assert User.__table__.columns["created_at"].type.timezone is True  # type: ignore[attr-defined]


def test_user_status_check_constraint() -> None:
    checks = [
        c.name
        for c in ControlBase.metadata.tables["control.users"].constraints
        if isinstance(c, CheckConstraint)
    ]
    assert "ck_users_status" in checks
    assert "ck_users_auth_provider" in checks


def test_brain_ingestion_columns() -> None:
    docs = BrainBase.metadata.tables["brain.documents"].columns
    assert {"version", "parents", "status", "acl_partial", "indexed_at"} <= set(docs.keys())
    acl = BrainBase.metadata.tables["brain.document_acl"]
    assert "role" in acl.columns
    assert "uq_document_acl_document_id_principal" in {c.name for c in acl.constraints}
    edges = BrainBase.metadata.tables["brain.edges"]
    (fk,) = edges.columns["chunk_id"].foreign_keys
    assert fk.ondelete == "CASCADE"
