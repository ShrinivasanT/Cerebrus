"""access rls: context functions, brain_search read grants and the real RLS policies

Replaces the Phase 2 deny-all placeholders. The role ``brain_search`` sees a row only when the
request's AccessContext (transaction-local settings ``app.principals`` / ``app.grants``, set by
``brain.access.apply_access_context``) allows it: the document's ACL names one of the caller's
principals AND an admin policy grants its (source type, classification level) (R1). Unset
settings mean empty arrays, so a forgotten context sees nothing (fail closed, R3).

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REQUIRED_ROLES = ("brain_search", "brain_worker", "control_plane")
PLACEHOLDER_TABLES = ["documents", "chunks", "document_acl"]
NEW_RLS_TABLES = ["entities", "entity_mentions", "edges"]
SEARCH_READ_TABLES = [
    "sources",
    "documents",
    "document_acl",
    "chunks",
    "entities",
    "entity_mentions",
    "edges",
    "principal_groups",
]

FUNCTIONS = [
    """
    CREATE FUNCTION brain.ctx_principals() RETURNS text[] LANGUAGE sql STABLE AS $$
        SELECT coalesce(
            string_to_array(nullif(current_setting('app.principals', true), ''), ','),
            '{}'::text[]
        )
    $$
    """,
    """
    CREATE FUNCTION brain.ctx_grants() RETURNS text[] LANGUAGE sql STABLE AS $$
        SELECT coalesce(
            string_to_array(nullif(current_setting('app.grants', true), ''), ','),
            '{}'::text[]
        )
    $$
    """,
]

# FOR SELECT TO brain_search. Subqueries inside a policy are themselves subject to RLS, so
# "chunk visible" means "its document is visible", and so on down the chain.
SEARCH_POLICIES = {
    # Only the caller's own principal rows: no recursion, and no "who else has access" leak.
    "document_acl": """
        principal_type || ':' || coalesce(principal_id, '') = ANY (brain.ctx_principals())
    """,
    "documents": """
        status = 'indexed'
        AND deleted_at IS NULL
        AND EXISTS (
            SELECT 1 FROM brain.sources s
            WHERE s.id = documents.source_id
              AND s.enabled
              AND s.type || ':' || documents.classification_level = ANY (brain.ctx_grants())
        )
        AND EXISTS (
            SELECT 1 FROM brain.document_acl a
            WHERE a.document_id = documents.id
              AND a.principal_type || ':' || coalesce(a.principal_id, '')
                  = ANY (brain.ctx_principals())
        )
    """,
    "chunks": """
        EXISTS (SELECT 1 FROM brain.documents d WHERE d.id = chunks.document_id)
    """,
    "entity_mentions": """
        EXISTS (SELECT 1 FROM brain.chunks c WHERE c.id = entity_mentions.chunk_id)
    """,
    "edges": """
        chunk_id IS NOT NULL
        AND EXISTS (SELECT 1 FROM brain.chunks c WHERE c.id = edges.chunk_id)
    """,
    # R5: an entity exists for the caller only through a mention in a chunk they can see.
    "entities": """
        EXISTS (SELECT 1 FROM brain.entity_mentions m WHERE m.entity_id = entities.id)
    """,
}


def _missing_roles() -> list[str]:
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
    for stmt in FUNCTIONS:
        op.execute(stmt)

    for table in PLACEHOLDER_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_placeholder_deny_all ON brain.{table}")

    # Ingestion must keep full access to the newly protected tables.
    for table in NEW_RLS_TABLES:
        op.execute(f"ALTER TABLE brain.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE brain.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_brain_worker_all ON brain.{table} "
            "FOR ALL TO brain_worker USING (true) WITH CHECK (true)"
        )

    for table in SEARCH_READ_TABLES:
        op.execute(f"GRANT SELECT ON brain.{table} TO brain_search")
    for table, predicate in SEARCH_POLICIES.items():
        op.execute(
            f"CREATE POLICY {table}_brain_search_select ON brain.{table} "
            f"FOR SELECT TO brain_search USING ({predicate})"
        )

    # The admin access preview builds contexts as control_plane (membership only, no RLS).
    op.execute("GRANT SELECT ON brain.principal_groups TO control_plane")

    op.execute(
        "CREATE INDEX ix_document_acl_principal_document "
        "ON brain.document_acl (principal_type, principal_id, document_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS brain.ix_document_acl_principal_document")
    for table in SEARCH_POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {table}_brain_search_select ON brain.{table}")
    for table in NEW_RLS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_brain_worker_all ON brain.{table}")
        op.execute(f"ALTER TABLE brain.{table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE brain.{table} DISABLE ROW LEVEL SECURITY")
    if not _missing_roles():
        for table in SEARCH_READ_TABLES:
            op.execute(f"REVOKE SELECT ON brain.{table} FROM brain_search")
        op.execute("REVOKE SELECT ON brain.principal_groups FROM control_plane")
    for table in PLACEHOLDER_TABLES:
        op.execute(
            f"CREATE POLICY {table}_placeholder_deny_all ON brain.{table} "
            "USING (current_setting('app.current_user_id', true) IS NOT NULL AND false)"
        )
    op.execute("DROP FUNCTION IF EXISTS brain.ctx_grants()")
    op.execute("DROP FUNCTION IF EXISTS brain.ctx_principals()")
