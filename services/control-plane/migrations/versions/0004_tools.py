"""tools: Composio sessions, write actions awaiting approval, and their audit function

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-24

agent_service may only flip a pending action's status (and clear its arguments): the
"pending → executing" UPDATE is what makes a write run at most once. Audit rows go through a
SECURITY DEFINER function that accepts only tool actions and never stores arguments.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TOOL_TABLES = ["tool_sessions", "pending_actions"]
AUDIT_FN = "record_tool_audit(uuid, text, text, text, uuid, boolean)"


def _role_exists(name: str) -> bool:
    row = op.get_bind().exec_driver_sql(f"SELECT 1 FROM pg_roles WHERE rolname = '{name}'").first()
    return row is not None


def upgrade() -> None:
    if not _role_exists("agent_service"):
        raise RuntimeError(
            "database role agent_service missing; run the db-roles service "
            "(infra/postgres/bootstrap/roles.sh) before migrating"
        )

    op.execute(
        """
        CREATE TABLE agent.tool_sessions (
            user_id uuid PRIMARY KEY REFERENCES control.users(id) ON DELETE CASCADE,
            session_id text NOT NULL,
            config_hash text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE agent.pending_actions (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id uuid NOT NULL REFERENCES control.users(id) ON DELETE CASCADE,
            channel text NOT NULL,
            conversation_ref text NOT NULL,
            toolkit text NOT NULL,
            tool_slug text NOT NULL,
            arguments jsonb NOT NULL DEFAULT '{}',
            status text NOT NULL DEFAULT 'pending',
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            decided_at timestamptz,
            CONSTRAINT ck_pending_actions_status CHECK (
                status IN ('pending', 'executing', 'executed', 'failed', 'rejected', 'expired')
            )
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_pending_actions_user_status ON agent.pending_actions (user_id, status)"
    )
    op.execute("CREATE INDEX ix_pending_actions_expires_at ON agent.pending_actions (expires_at)")

    op.execute(
        """
        CREATE FUNCTION control.record_tool_audit(
            p_user_id uuid, p_action text, p_toolkit text, p_slug text, p_pending_id uuid,
            p_ok boolean
        ) RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, control
        AS $$
        BEGIN
            IF p_action NOT IN (
                'tool.propose', 'tool.approve', 'tool.reject', 'tool.execute',
                'tool.connect', 'tool.disconnect'
            ) THEN
                RAISE EXCEPTION 'unsupported audit action';
            END IF;
            INSERT INTO control.audit_log (actor_user_id, action, target_type, target_id, metadata)
            VALUES (
                p_user_id, p_action,
                CASE WHEN p_pending_id IS NULL THEN 'toolkit' ELSE 'pending_action' END,
                COALESCE(p_pending_id::text, p_toolkit),
                jsonb_strip_nulls(
                    jsonb_build_object('toolkit', p_toolkit, 'slug', p_slug, 'ok', p_ok)
                )
            );
        END;
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION control.{AUDIT_FN} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION control.{AUDIT_FN} TO agent_service")

    for table in TOOL_TABLES:
        op.execute(f"GRANT SELECT, INSERT, DELETE ON agent.{table} TO agent_service")
    op.execute(
        "GRANT UPDATE (status, decided_at, arguments) ON agent.pending_actions TO agent_service"
    )
    op.execute("GRANT UPDATE (session_id, config_hash) ON agent.tool_sessions TO agent_service")


def downgrade() -> None:
    if _role_exists("agent_service"):
        for table in TOOL_TABLES:
            op.execute(f"REVOKE ALL ON agent.{table} FROM agent_service")
    op.execute(f"DROP FUNCTION IF EXISTS control.{AUDIT_FN}")
    for table in reversed(TOOL_TABLES):
        op.execute(f"DROP TABLE IF EXISTS agent.{table}")
