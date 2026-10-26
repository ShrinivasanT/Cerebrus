"""dashboard: runtime settings, config revision, service status, tool policies, trace spans

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-25

Settings an admin edits in the dashboard live here (credentials stay in control.secrets). Every
settings or vault change bumps control.config_revision in the same transaction; services poll
the control plane and report the revision they applied in control.service_status.

control_plane gets read/write on the new control tables through the schema's default
privileges (infra/postgres/init/01-init.sh). The agent reads tool policies only through
control.user_toolkit_access(). Trace spans never hold text: attrs is scalar-only.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SPAN_WRITERS = ["agent_service", "brain_search", "brain_worker"]
ACCESS_FN = "user_toolkit_access(uuid)"


def _role_exists(name: str) -> bool:
    row = op.get_bind().exec_driver_sql(f"SELECT 1 FROM pg_roles WHERE rolname = '{name}'").first()
    return row is not None


def upgrade() -> None:
    for role in ["control_plane", *SPAN_WRITERS]:
        if not _role_exists(role):
            raise RuntimeError(
                f"database role {role} missing; run the db-roles service "
                "(infra/postgres/bootstrap/roles.sh) before migrating"
            )
    if (
        op.get_bind().exec_driver_sql("SELECT 1 FROM pg_namespace WHERE nspname = 'obs'").first()
        is None
    ):
        raise RuntimeError("schema obs missing; run the db-roles service before migrating")

    # --- settings and config distribution ---------------------------------------------------
    op.execute(
        """
        CREATE TABLE control.settings (
            key text PRIMARY KEY,
            value jsonb NOT NULL,
            updated_by uuid REFERENCES control.users(id) ON DELETE SET NULL,
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_settings_key CHECK (key ~ '^[a-z][a-z0-9_]*(\\.[a-z][a-z0-9_]*)+$')
        )
        """
    )
    op.execute(
        """
        CREATE TABLE control.config_revision (
            id smallint PRIMARY KEY DEFAULT 1,
            revision bigint NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_config_revision_single CHECK (id = 1)
        )
        """
    )
    op.execute("INSERT INTO control.config_revision (id, revision) VALUES (1, 0)")
    op.execute(
        """
        CREATE TABLE control.service_status (
            service text PRIMARY KEY,
            revision bigint NOT NULL,
            ok boolean NOT NULL,
            error_code text,
            reported_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_service_status_error_code CHECK (
                error_code IS NULL OR error_code ~ '^[a-z0-9_]{1,64}$'
            )
        )
        """
    )

    # --- tool policies ------------------------------------------------------------------------
    # A toolkit with no rows keeps the Phase 5 default (every linked, active user: read+write).
    # Once a toolkit has any row, only users matching a row get it ('write' implies read).
    op.execute(
        """
        CREATE TABLE control.tool_policies (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            toolkit text NOT NULL,
            role_id uuid REFERENCES control.roles(id) ON DELETE RESTRICT,
            department_id uuid REFERENCES control.departments(id) ON DELETE RESTRICT,
            access text NOT NULL,
            created_by uuid REFERENCES control.users(id) ON DELETE SET NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_tool_policies_access CHECK (access IN ('read', 'write')),
            CONSTRAINT ck_tool_policies_toolkit CHECK (toolkit ~ '^[a-z][a-z0-9_]{0,63}$'),
            CONSTRAINT uq_tool_policies_rule UNIQUE NULLS NOT DISTINCT
                (toolkit, role_id, department_id)
        )
        """
    )
    op.execute("CREATE INDEX ix_tool_policies_toolkit ON control.tool_policies (toolkit)")
    op.execute(
        """
        CREATE FUNCTION control.user_toolkit_access(p_user_id uuid)
        RETURNS TABLE (toolkit text, access text)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, control
        AS $$
            -- One row per toolkit that has rules: the best access this user gets, or 'none'.
            -- Toolkits absent from the result have no rules (default: read+write).
            SELECT p.toolkit,
                   CASE
                       WHEN bool_or(m.matched AND p.access = 'write') THEN 'write'
                       WHEN bool_or(m.matched) THEN 'read'
                       ELSE 'none'
                   END
              FROM control.tool_policies p
              CROSS JOIN LATERAL (
                  SELECT (p.role_id IS NULL OR EXISTS (
                              SELECT 1 FROM control.user_roles ur
                               WHERE ur.user_id = p_user_id AND ur.role_id = p.role_id))
                     AND (p.department_id IS NULL OR EXISTS (
                              SELECT 1 FROM control.user_departments ud
                               WHERE ud.user_id = p_user_id
                                 AND ud.department_id = p.department_id)) AS matched
              ) m
             GROUP BY p.toolkit
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION control.{ACCESS_FN} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION control.{ACCESS_FN} TO agent_service")

    # --- trace spans --------------------------------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION obs.attrs_are_scalar(p jsonb) RETURNS boolean
        LANGUAGE sql IMMUTABLE
        SET search_path = pg_catalog
        AS $$
            SELECT jsonb_typeof(p) = 'object'
               AND NOT EXISTS (
                   SELECT 1 FROM jsonb_each(p) e
                    WHERE jsonb_typeof(e.value) NOT IN ('number', 'boolean', 'string', 'null')
                       OR (jsonb_typeof(e.value) = 'string' AND length(e.value #>> '{}') > 64)
                       OR length(e.key) > 64
               )
        $$
        """
    )
    op.execute(
        """
        CREATE TABLE obs.trace_spans (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            trace_id text NOT NULL,
            span_id text NOT NULL,
            parent_id text,
            span text NOT NULL,
            service text NOT NULL,
            started_at timestamptz NOT NULL,
            duration_ms double precision NOT NULL,
            status text NOT NULL,
            user_id uuid,
            attrs jsonb NOT NULL DEFAULT '{}',
            CONSTRAINT ck_trace_spans_status CHECK (status IN ('ok', 'error')),
            CONSTRAINT ck_trace_spans_ids CHECK (
                length(trace_id) <= 128 AND length(span_id) <= 64
                AND (parent_id IS NULL OR length(parent_id) <= 64)
            ),
            CONSTRAINT ck_trace_spans_span CHECK (span ~ '^[a-z][a-z0-9_]*(\\.[a-z][a-z0-9_]*)+$'),
            CONSTRAINT ck_trace_spans_attrs CHECK (obs.attrs_are_scalar(attrs))
        )
        """
    )
    op.execute("CREATE INDEX ix_trace_spans_trace_id ON obs.trace_spans (trace_id)")
    op.execute("CREATE INDEX ix_trace_spans_started_at ON obs.trace_spans (started_at)")
    op.execute("CREATE INDEX ix_trace_spans_span ON obs.trace_spans (span, started_at)")
    for role in SPAN_WRITERS:
        op.execute(f"GRANT INSERT ON obs.trace_spans TO {role}")
    op.execute("GRANT SELECT, DELETE ON obs.trace_spans TO control_plane")


def downgrade() -> None:
    for role in SPAN_WRITERS:
        if _role_exists(role):
            op.execute(f"REVOKE ALL ON obs.trace_spans FROM {role}")
    op.execute("DROP TABLE IF EXISTS obs.trace_spans")
    op.execute("DROP FUNCTION IF EXISTS obs.attrs_are_scalar(jsonb)")
    op.execute(f"DROP FUNCTION IF EXISTS control.{ACCESS_FN}")
    op.execute("DROP TABLE IF EXISTS control.tool_policies")
    op.execute("DROP TABLE IF EXISTS control.service_status")
    op.execute("DROP TABLE IF EXISTS control.config_revision")
    op.execute("DROP TABLE IF EXISTS control.settings")
    # The obs schema belongs to roles.sh and stays.
