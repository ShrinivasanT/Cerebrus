"""ingestion: document status/version columns, ACL roles, sync state, folders, webhooks, RLS

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TABLES = ["webhook_receipts", "drive_watch_channels", "drive_folders", "source_sync_state"]
RLS_TABLES = ["documents", "chunks", "document_acl"]
REQUIRED_ROLES = ("brain_worker", "event_receiver", "control_plane")

UPGRADE = [
    # --- documents ------------------------------------------------------------------------------
    "ALTER TABLE brain.documents ADD COLUMN version text",
    "ALTER TABLE brain.documents ADD COLUMN parents text[] NOT NULL DEFAULT '{}'",
    "ALTER TABLE brain.documents ADD COLUMN size_bytes bigint",
    "ALTER TABLE brain.documents ADD COLUMN status text NOT NULL DEFAULT 'pending'",
    "ALTER TABLE brain.documents ADD COLUMN skip_reason text",
    "ALTER TABLE brain.documents ADD COLUMN last_error text",
    "ALTER TABLE brain.documents ADD COLUMN acl_partial boolean NOT NULL DEFAULT false",
    "ALTER TABLE brain.documents ADD COLUMN acl_synced_at timestamptz",
    "ALTER TABLE brain.documents ADD COLUMN indexed_at timestamptz",
    """
    ALTER TABLE brain.documents ADD CONSTRAINT ck_documents_status
        CHECK (status IN ('pending', 'indexed', 'skipped', 'failed', 'deleted'))
    """,
    "CREATE INDEX ix_documents_status ON brain.documents (status)",
    # --- document_acl ---------------------------------------------------------------------------
    "ALTER TABLE brain.document_acl ADD COLUMN role text",
    """
    ALTER TABLE brain.document_acl ADD CONSTRAINT uq_document_acl_document_id_principal
        UNIQUE NULLS NOT DISTINCT (document_id, principal_type, principal_id)
    """,
    # --- chunks / edges -------------------------------------------------------------------------
    "ALTER TABLE brain.chunks ADD COLUMN embedding_model text",
    # An edge exists only because of the chunk it was extracted from.
    "ALTER TABLE brain.edges DROP CONSTRAINT edges_chunk_id_fkey",
    """
    ALTER TABLE brain.edges ADD CONSTRAINT fk_edges_chunk_id_chunks
        FOREIGN KEY (chunk_id) REFERENCES brain.chunks (id) ON DELETE CASCADE
    """,
    # --- new tables -----------------------------------------------------------------------------
    """
    CREATE TABLE brain.source_sync_state (
        source_id uuid PRIMARY KEY REFERENCES brain.sources (id) ON DELETE CASCADE,
        cursor text,
        last_backfill_at timestamptz,
        last_poll_at timestamptz,
        last_reconcile_at timestamptz,
        last_group_sync_at timestamptz,
        documents_indexed integer NOT NULL DEFAULT 0,
        documents_failed integer NOT NULL DEFAULT 0,
        last_error text,
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE brain.drive_folders (
        source_id uuid NOT NULL REFERENCES brain.sources (id) ON DELETE CASCADE,
        folder_id text NOT NULL,
        name text,
        parents text[] NOT NULL DEFAULT '{}',
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (source_id, folder_id)
    )
    """,
    """
    CREATE TABLE brain.drive_watch_channels (
        channel_id text PRIMARY KEY,
        source_id uuid NOT NULL REFERENCES brain.sources (id) ON DELETE CASCADE,
        resource_id text NOT NULL,
        expires_at timestamptz NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX ix_drive_watch_channels_source_id ON brain.drive_watch_channels (source_id)",
    """
    CREATE TABLE brain.webhook_receipts (
        channel_id text NOT NULL,
        message_number bigint NOT NULL,
        received_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (channel_id, message_number)
    )
    """,
    "CREATE INDEX ix_webhook_receipts_received_at ON brain.webhook_receipts (received_at)",
]

GRANTS = [
    # The control plane manages sources and reads sync state; nothing else in `brain`.
    "GRANT USAGE ON SCHEMA brain TO control_plane",
    "GRANT SELECT, INSERT, UPDATE ON brain.sources TO control_plane",
    "GRANT SELECT ON brain.source_sync_state TO control_plane",
    # The event receiver only records webhook receipts (dedupe).
    "GRANT USAGE ON SCHEMA brain TO event_receiver",
    "GRANT SELECT, INSERT ON brain.webhook_receipts TO event_receiver",
]


def _missing_roles() -> list[str]:
    # Constant names only, so a literal list is safe (and avoids driver paramstyle differences).
    names = ", ".join(f"'{r}'" for r in REQUIRED_ROLES)
    rows = (
        op.get_bind()
        .exec_driver_sql(f"SELECT rolname FROM pg_roles WHERE rolname IN ({names})")
        .all()
    )
    present = {r[0] for r in rows}
    return [r for r in REQUIRED_ROLES if r not in present]


def upgrade() -> None:
    missing = _missing_roles()
    if missing:
        raise RuntimeError(
            f"database roles missing: {', '.join(missing)}; run the db-roles service "
            "(infra/postgres/bootstrap/roles.sh) before migrating"
        )
    for stmt in UPGRADE:
        op.execute(stmt)
    for stmt in GRANTS:
        op.execute(stmt)
    # R3: the deny-all placeholder still applies to every other role (TODO(phase-3)).
    for table in RLS_TABLES:
        op.execute(
            f"CREATE POLICY {table}_brain_worker_all ON brain.{table} "
            "FOR ALL TO brain_worker USING (true) WITH CHECK (true)"
        )


def downgrade() -> None:
    for table in RLS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_brain_worker_all ON brain.{table}")
    if not _missing_roles():
        op.execute("REVOKE ALL ON brain.sources FROM control_plane")
    for table in NEW_TABLES:
        op.execute(f"DROP TABLE IF EXISTS brain.{table}")
    op.execute("ALTER TABLE brain.edges DROP CONSTRAINT fk_edges_chunk_id_chunks")
    op.execute(
        "ALTER TABLE brain.edges ADD CONSTRAINT edges_chunk_id_fkey "
        "FOREIGN KEY (chunk_id) REFERENCES brain.chunks (id)"
    )
    op.execute("ALTER TABLE brain.chunks DROP COLUMN embedding_model")
    op.execute(
        "ALTER TABLE brain.document_acl DROP CONSTRAINT uq_document_acl_document_id_principal"
    )
    op.execute("ALTER TABLE brain.document_acl DROP COLUMN role")
    op.execute("DROP INDEX IF EXISTS brain.ix_documents_status")
    op.execute("ALTER TABLE brain.documents DROP CONSTRAINT ck_documents_status")
    for column in (
        "indexed_at",
        "acl_synced_at",
        "acl_partial",
        "last_error",
        "skip_reason",
        "status",
        "size_bytes",
        "parents",
        "version",
    ):
        op.execute(f"ALTER TABLE brain.documents DROP COLUMN {column}")
