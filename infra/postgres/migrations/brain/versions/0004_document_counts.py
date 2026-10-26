"""document counts: per-source, per-status document counts for the dashboard

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-25

control_plane has no access to brain.documents (RLS, row data). This SECURITY DEFINER function
returns only counts. It is owned by brain_counts (NOLOGIN, roles.sh), which alone gets a SELECT
policy and column grant on brain.documents; the migrator (table owner, FORCE RLS) and every
login role still see no rows.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FN = "brain.source_document_counts()"


def upgrade() -> None:
    op.execute("GRANT SELECT (source_id, status) ON brain.documents TO brain_counts")
    op.execute(
        "CREATE POLICY documents_brain_counts_select ON brain.documents "
        "FOR SELECT TO brain_counts USING (true)"
    )
    op.execute(
        """
        CREATE FUNCTION brain.source_document_counts()
        RETURNS TABLE (source_id uuid, status text, count bigint)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, brain
        AS $$
            SELECT d.source_id, d.status, count(*)
              FROM brain.documents d
             GROUP BY d.source_id, d.status
        $$
        """
    )
    op.execute(f"ALTER FUNCTION {FN} OWNER TO brain_counts")
    op.execute(f"REVOKE ALL ON FUNCTION {FN} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {FN} TO control_plane")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {FN}")
    op.execute("DROP POLICY IF EXISTS documents_brain_counts_select ON brain.documents")
    op.execute("REVOKE SELECT (source_id, status) ON brain.documents FROM brain_counts")
