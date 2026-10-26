"""user drives: the shared "User Drives" source, document fetchers and per-user Drive cursors

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-26

Every user who connects their own Google Drive (Phase 7) feeds one shared source of type
``google_drive_users``. Documents keep ``UNIQUE (source_id, external_id)``, so a file reported by
several users is stored once; ``document_fetchers`` lists who can read it (whose token a fetch
may use), and a document with no fetchers left is deleted. ``user_drive_cursors`` has a row per
connected user: the scheduler polls and reconciles each one.

Neither table holds content or tokens. brain_worker gets read/write through the schema's default
privileges (bootstrap/roles.sh); brain_search and control_plane get nothing.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCE_TYPE = "google_drive_users"


def upgrade() -> None:
    op.execute(
        f"""
        INSERT INTO brain.sources (type, name, config, enabled)
        SELECT '{SOURCE_TYPE}', 'User Drives', '{{"default_level": "internal"}}'::jsonb, true
        WHERE NOT EXISTS (SELECT 1 FROM brain.sources WHERE type = '{SOURCE_TYPE}')
        """
    )
    # A downgrade only disables the source (its documents reference it): turn it back on.
    op.execute(f"UPDATE brain.sources SET enabled = true WHERE type = '{SOURCE_TYPE}'")
    op.execute(
        """
        CREATE TABLE brain.document_fetchers (
            document_id uuid NOT NULL REFERENCES brain.documents (id) ON DELETE CASCADE,
            user_id uuid NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (document_id, user_id)
        )
        """
    )
    op.execute("CREATE INDEX ix_document_fetchers_user_id ON brain.document_fetchers (user_id)")
    op.execute(
        """
        CREATE TABLE brain.user_drive_cursors (
            user_id uuid PRIMARY KEY,
            page_token text,
            last_backfill_at timestamptz,
            last_poll_at timestamptz,
            last_reconcile_at timestamptz,
            last_error text,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS brain.user_drive_cursors")
    op.execute("DROP TABLE IF EXISTS brain.document_fetchers")
    # The source's documents (if any) reference it; leave it disabled rather than fail.
    op.execute(f"UPDATE brain.sources SET enabled = false WHERE type = '{SOURCE_TYPE}'")
