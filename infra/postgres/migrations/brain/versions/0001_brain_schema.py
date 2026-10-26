"""brain schema: sources, documents, ACLs, chunks, graph, groups, placeholder RLS

Revision ID: 0001
Revises:
Create Date: 2026-10-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = [
    "principal_groups",
    "entity_mentions",
    "edges",
    "entities",
    "chunks",
    "document_acl",
    "documents",
    "sources",
]
RLS_TABLES = ["documents", "chunks", "document_acl"]

UPGRADE = [
    """
    CREATE TABLE brain.sources (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        type text NOT NULL,
        name text NOT NULL,
        config jsonb NOT NULL DEFAULT '{}'::jsonb,
        enabled boolean NOT NULL DEFAULT false,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE brain.documents (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        source_id uuid NOT NULL REFERENCES brain.sources (id),
        external_id text NOT NULL,
        title text,
        url text,
        mime_type text,
        -- Names control.classification_levels.name. No cross-schema FK on purpose: the brain
        -- schema stays independently migratable and its role never needs access to control.
        classification_level text NOT NULL,
        minio_key text,
        content_hash text,
        source_updated_at timestamptz,
        deleted_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uq_documents_source_id_external_id UNIQUE (source_id, external_id)
    )
    """,
    "CREATE INDEX ix_documents_source_id ON brain.documents (source_id)",
    """
    CREATE TABLE brain.document_acl (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        document_id uuid NOT NULL REFERENCES brain.documents (id) ON DELETE CASCADE,
        principal_type text NOT NULL,
        principal_id text,
        CONSTRAINT ck_document_acl_principal_type
            CHECK (principal_type IN ('user', 'group', 'domain', 'anyone'))
    )
    """,
    "CREATE INDEX ix_document_acl_document_id ON brain.document_acl (document_id)",
    "CREATE INDEX ix_document_acl_principal ON brain.document_acl (principal_type, principal_id)",
    """
    CREATE TABLE brain.chunks (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        document_id uuid NOT NULL REFERENCES brain.documents (id) ON DELETE CASCADE,
        ordinal integer NOT NULL,
        text text NOT NULL,
        embedding vector(1536),
        tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
        token_count integer,
        CONSTRAINT uq_chunks_document_id_ordinal UNIQUE (document_id, ordinal)
    )
    """,
    "CREATE INDEX ix_chunks_embedding_hnsw ON brain.chunks "
    "USING hnsw (embedding vector_cosine_ops)",
    "CREATE INDEX ix_chunks_tsv ON brain.chunks USING gin (tsv)",
    """
    CREATE TABLE brain.entities (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        type text NOT NULL,
        name text NOT NULL,
        normalized_name text NOT NULL,
        CONSTRAINT uq_entities_type_normalized_name UNIQUE (type, normalized_name)
    )
    """,
    """
    CREATE TABLE brain.edges (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        from_entity_id uuid NOT NULL REFERENCES brain.entities (id),
        to_entity_id uuid NOT NULL REFERENCES brain.entities (id),
        relation text NOT NULL,
        chunk_id uuid REFERENCES brain.chunks (id)
    )
    """,
    "CREATE INDEX ix_edges_from_entity_id ON brain.edges (from_entity_id)",
    "CREATE INDEX ix_edges_to_entity_id ON brain.edges (to_entity_id)",
    "CREATE INDEX ix_edges_chunk_id ON brain.edges (chunk_id)",
    """
    CREATE TABLE brain.entity_mentions (
        entity_id uuid NOT NULL REFERENCES brain.entities (id) ON DELETE CASCADE,
        chunk_id uuid NOT NULL REFERENCES brain.chunks (id) ON DELETE CASCADE,
        PRIMARY KEY (entity_id, chunk_id)
    )
    """,
    "CREATE INDEX ix_entity_mentions_chunk_id ON brain.entity_mentions (chunk_id)",
    # Synced from Google groups in phase 2.
    """
    CREATE TABLE brain.principal_groups (
        group_id text NOT NULL,
        member_type text NOT NULL,
        member_id text NOT NULL,
        PRIMARY KEY (group_id, member_type, member_id),
        CONSTRAINT ck_principal_groups_member_type CHECK (member_type IN ('user', 'group'))
    )
    """,
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)
    # TODO(phase-3): replace the deny-all placeholder with the real permission policy
    # driven by app.current_user_id (document_acl + classification vs. user clearance).
    for table in RLS_TABLES:
        op.execute(f"ALTER TABLE brain.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE brain.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_placeholder_deny_all ON brain.{table} "
            "USING (current_setting('app.current_user_id', true) IS NOT NULL AND false)"
        )


def downgrade() -> None:
    for table in RLS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_placeholder_deny_all ON brain.{table}")
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS brain.{table}")
