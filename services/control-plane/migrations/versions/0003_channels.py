"""channels: link codes, the agent schema, and the agent_service role's narrow access

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-23

The agent never writes control tables directly. Linking and unlinking go through two
SECURITY DEFINER functions that do the whole step atomically and write the audit row.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AGENT_TABLES = ["conversation_turns", "processed_messages", "link_attempts"]


def _role_exists(name: str) -> bool:
    row = op.get_bind().exec_driver_sql(f"SELECT 1 FROM pg_roles WHERE rolname = '{name}'").first()
    return row is not None


def upgrade() -> None:
    if not _role_exists("agent_service"):
        raise RuntimeError(
            "database role agent_service missing; run the db-roles service "
            "(infra/postgres/bootstrap/roles.sh) before migrating"
        )
    if (
        op.get_bind().exec_driver_sql("SELECT 1 FROM pg_namespace WHERE nspname = 'agent'").first()
        is None
    ):
        raise RuntimeError("schema agent missing; run the db-roles service before migrating")

    # --- control.link_codes ---------------------------------------------------------------
    # Only the sha256 of a code is stored. control_plane gets read/write through the schema's
    # default privileges; agent_service gets nothing (it redeems via the function below).
    op.execute(
        """
        CREATE TABLE control.link_codes (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id uuid NOT NULL REFERENCES control.users(id) ON DELETE CASCADE,
            channel text NOT NULL,
            code_hash text NOT NULL,
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_link_codes_code_hash UNIQUE (code_hash),
            CONSTRAINT ck_link_codes_code_hash CHECK (code_hash ~ '^[0-9a-f]{64}$')
        )
        """
    )
    op.execute("CREATE INDEX ix_link_codes_user_id ON control.link_codes (user_id)")

    # --- agent schema -----------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE agent.conversation_turns (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            channel text NOT NULL,
            conversation_ref text NOT NULL,
            user_id uuid REFERENCES control.users(id) ON DELETE CASCADE,
            role text NOT NULL,
            text text NOT NULL,
            cited_chunk_ids uuid[] NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_conversation_turns_role CHECK (role IN ('user', 'assistant'))
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_conversation_turns_conversation "
        "ON agent.conversation_turns (channel, conversation_ref, created_at)"
    )
    op.execute("CREATE INDEX ix_conversation_turns_user_id ON agent.conversation_turns (user_id)")
    op.execute(
        """
        CREATE TABLE agent.processed_messages (
            dedupe_key text PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_processed_messages_created_at ON agent.processed_messages (created_at)"
    )
    # external_hash = sha256 hex of the channel user id: rate limiting without storing the id.
    op.execute(
        """
        CREATE TABLE agent.link_attempts (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            channel text NOT NULL,
            external_hash text NOT NULL,
            attempted_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_link_attempts_lookup "
        "ON agent.link_attempts (channel, external_hash, attempted_at)"
    )

    # --- functions --------------------------------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION control.redeem_link_code(
            p_code_hash text, p_channel text, p_external_id text
        ) RETURNS TABLE (result text, linked_user_id uuid)
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, control
        AS $$
        DECLARE
            v_code_id uuid;
            v_user_id uuid;
            v_status text;
            v_existing uuid;
            v_identity_id uuid;
        BEGIN
            SELECT c.id, c.user_id INTO v_code_id, v_user_id
              FROM control.link_codes c
             WHERE c.code_hash = p_code_hash
               AND c.channel = p_channel
               AND c.used_at IS NULL
               AND c.expires_at > now()
               FOR UPDATE;
            IF NOT FOUND THEN
                RETURN QUERY SELECT 'invalid'::text, NULL::uuid;
                RETURN;
            END IF;

            SELECT u.status INTO v_status FROM control.users u WHERE u.id = v_user_id;
            IF v_status IS DISTINCT FROM 'active' AND v_status IS DISTINCT FROM 'pending' THEN
                RETURN QUERY SELECT 'disabled'::text, NULL::uuid;
                RETURN;
            END IF;

            SELECT i.user_id INTO v_existing
              FROM control.identities i
             WHERE i.provider = p_channel AND i.external_id = p_external_id;
            IF FOUND AND v_existing <> v_user_id THEN
                RETURN QUERY SELECT 'already_linked'::text, NULL::uuid;
                RETURN;
            END IF;

            UPDATE control.link_codes c SET used_at = now() WHERE c.id = v_code_id;
            IF FOUND AND v_existing = v_user_id THEN
                -- Same account linked again: consume the code, nothing else changes.
                RETURN QUERY SELECT 'ok'::text, v_user_id;
                RETURN;
            END IF;

            INSERT INTO control.identities (user_id, provider, external_id)
            VALUES (v_user_id, p_channel, p_external_id)
            RETURNING id INTO v_identity_id;
            INSERT INTO control.audit_log (actor_user_id, action, target_type, target_id, metadata)
            VALUES (
                v_user_id, 'identity.link', 'identity', v_identity_id::text,
                jsonb_build_object('provider', p_channel, 'via', 'link_code')
            );
            RETURN QUERY SELECT 'ok'::text, v_user_id;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION control.unlink_identity(p_channel text, p_external_id text)
        RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, control
        AS $$
        DECLARE
            v_identity_id uuid;
            v_user_id uuid;
        BEGIN
            DELETE FROM control.identities i
             WHERE i.provider = p_channel AND i.external_id = p_external_id
            RETURNING i.id, i.user_id INTO v_identity_id, v_user_id;
            IF NOT FOUND THEN
                RETURN false;
            END IF;
            INSERT INTO control.audit_log (actor_user_id, action, target_type, target_id, metadata)
            VALUES (
                v_user_id, 'identity.unlink', 'identity', v_identity_id::text,
                jsonb_build_object('provider', p_channel, 'via', 'chat')
            );
            RETURN true;
        END;
        $$
        """
    )
    for fn in ("redeem_link_code(text, text, text)", "unlink_identity(text, text)"):
        op.execute(f"REVOKE ALL ON FUNCTION control.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION control.{fn} TO agent_service")

    # --- agent_service grants ---------------------------------------------------------------
    op.execute("GRANT SELECT (id, email, status) ON control.users TO agent_service")
    op.execute("GRANT SELECT ON control.identities TO agent_service")
    for table in AGENT_TABLES:
        op.execute(f"GRANT SELECT, INSERT, DELETE ON agent.{table} TO agent_service")


def downgrade() -> None:
    if _role_exists("agent_service"):
        for table in AGENT_TABLES:
            op.execute(f"REVOKE ALL ON agent.{table} FROM agent_service")
        op.execute("REVOKE SELECT ON control.identities FROM agent_service")
        op.execute("REVOKE SELECT (id, email, status) ON control.users FROM agent_service")
    op.execute("DROP FUNCTION IF EXISTS control.unlink_identity(text, text)")
    op.execute("DROP FUNCTION IF EXISTS control.redeem_link_code(text, text, text)")
    for table in AGENT_TABLES:
        op.execute(f"DROP TABLE IF EXISTS agent.{table}")
    op.execute("DROP TABLE IF EXISTS control.link_codes")
    # The agent schema itself belongs to roles.sh and stays.
