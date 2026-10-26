"""control schema: users, roles, departments, secrets, policies, tokens, audit log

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
    "audit_log",
    "refresh_tokens",
    "policies",
    "secrets",
    "identities",
    "classification_levels",
    "user_departments",
    "departments",
    "user_roles",
    "roles",
    "users",
]

UPGRADE = [
    """
    CREATE TABLE control.users (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        email citext NOT NULL,
        name text,
        password_hash text,
        status text NOT NULL DEFAULT 'pending',
        auth_provider text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        approved_by uuid REFERENCES control.users (id),
        approved_at timestamptz,
        CONSTRAINT uq_users_email UNIQUE (email),
        CONSTRAINT ck_users_status CHECK (status IN ('pending', 'active', 'disabled')),
        CONSTRAINT ck_users_auth_provider CHECK (auth_provider IN ('password', 'google'))
    )
    """,
    "CREATE INDEX ix_users_approved_by ON control.users (approved_by)",
    """
    CREATE TABLE control.roles (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        name text NOT NULL UNIQUE,
        description text
    )
    """,
    """
    CREATE TABLE control.user_roles (
        user_id uuid NOT NULL REFERENCES control.users (id) ON DELETE CASCADE,
        role_id uuid NOT NULL REFERENCES control.roles (id) ON DELETE CASCADE,
        PRIMARY KEY (user_id, role_id)
    )
    """,
    "CREATE INDEX ix_user_roles_role_id ON control.user_roles (role_id)",
    """
    CREATE TABLE control.departments (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        name text NOT NULL UNIQUE
    )
    """,
    """
    CREATE TABLE control.user_departments (
        user_id uuid NOT NULL REFERENCES control.users (id) ON DELETE CASCADE,
        department_id uuid NOT NULL REFERENCES control.departments (id) ON DELETE CASCADE,
        PRIMARY KEY (user_id, department_id)
    )
    """,
    "CREATE INDEX ix_user_departments_department_id ON control.user_departments (department_id)",
    """
    CREATE TABLE control.classification_levels (
        name text PRIMARY KEY,
        rank integer NOT NULL UNIQUE
    )
    """,
    """
    CREATE TABLE control.identities (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        user_id uuid NOT NULL REFERENCES control.users (id) ON DELETE CASCADE,
        provider text NOT NULL,
        external_id text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uq_identities_provider_external_id UNIQUE (provider, external_id)
    )
    """,
    "CREATE INDEX ix_identities_user_id ON control.identities (user_id)",
    """
    CREATE TABLE control.secrets (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        name text NOT NULL UNIQUE,
        ciphertext bytea NOT NULL,
        nonce bytea NOT NULL,
        key_version integer NOT NULL,
        created_by uuid NOT NULL REFERENCES control.users (id),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX ix_secrets_created_by ON control.secrets (created_by)",
    """
    CREATE TABLE control.policies (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        source_type text NOT NULL,
        role_id uuid REFERENCES control.roles (id),
        department_id uuid REFERENCES control.departments (id),
        max_level text NOT NULL REFERENCES control.classification_levels (name),
        -- R2: automation only tightens access. Only 'allow' now; deny/widen come later.
        effect text NOT NULL DEFAULT 'allow',
        created_by uuid NOT NULL REFERENCES control.users (id),
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_policies_effect CHECK (effect = 'allow')
    )
    """,
    "CREATE INDEX ix_policies_role_id ON control.policies (role_id)",
    "CREATE INDEX ix_policies_department_id ON control.policies (department_id)",
    "CREATE INDEX ix_policies_max_level ON control.policies (max_level)",
    "CREATE INDEX ix_policies_created_by ON control.policies (created_by)",
    """
    CREATE TABLE control.refresh_tokens (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        user_id uuid NOT NULL REFERENCES control.users (id) ON DELETE CASCADE,
        token_hash text NOT NULL UNIQUE,
        expires_at timestamptz NOT NULL,
        revoked_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX ix_refresh_tokens_user_id ON control.refresh_tokens (user_id)",
    """
    CREATE TABLE control.audit_log (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        actor_user_id uuid REFERENCES control.users (id) ON DELETE SET NULL,
        action text NOT NULL,
        target_type text,
        target_id text,
        metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX ix_audit_log_actor_user_id ON control.audit_log (actor_user_id)",
    """
    INSERT INTO control.classification_levels (name, rank) VALUES
        ('public', 0), ('internal', 1), ('confidential', 2), ('restricted', 3)
    """,
    """
    INSERT INTO control.roles (name, description) VALUES
        ('admin', 'Full administrative access to the control plane'),
        ('member', 'Regular employee; access is governed by policies')
    """,
]


def _control_plane_exists() -> bool:
    row = (
        op.get_bind()
        .exec_driver_sql("SELECT 1 FROM pg_roles WHERE rolname = 'control_plane'")
        .first()
    )
    return row is not None


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)
    # Append-only audit log. Default privileges grant control_plane UPDATE/DELETE on new
    # tables, so take them away explicitly.
    if _control_plane_exists():
        op.execute("REVOKE UPDATE, DELETE ON control.audit_log FROM control_plane")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS control.{table}")
