"""user portal: onboarding state and per-user Google Drive connections

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-26

A user who has never finished (or skipped) onboarding has ``onboarded_at`` NULL. Existing users
are marked onboarded so only accounts approved from now on see the wizard.

``user_drive_connections`` records a user's own Drive connection; the refresh token itself is the
vault secret ``user.<user_id>.drive_token``. control_plane gets read/write through the schema's
default privileges (infra/postgres/init/01-init.sh). It may also call
control.user_toolkit_access() now, for the user's own Profile page (/me/access).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACCESS_FN = "control.user_toolkit_access(uuid)"


def upgrade() -> None:
    op.execute("ALTER TABLE control.users ADD COLUMN onboarded_at timestamptz")
    op.execute("UPDATE control.users SET onboarded_at = now() WHERE status <> 'pending'")
    op.execute(
        """
        CREATE TABLE control.user_drive_connections (
            user_id uuid PRIMARY KEY REFERENCES control.users(id) ON DELETE CASCADE,
            google_email text,
            status text NOT NULL DEFAULT 'connected',
            last_error text,
            connected_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_user_drive_connections_status
                CHECK (status IN ('connected', 'error', 'revoked')),
            CONSTRAINT ck_user_drive_connections_last_error
                CHECK (last_error IS NULL OR last_error ~ '^[a-z0-9_]{1,64}$')
        )
        """
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION {ACCESS_FN} TO control_plane")


def downgrade() -> None:
    op.execute(f"REVOKE EXECUTE ON FUNCTION {ACCESS_FN} FROM control_plane")
    op.execute("DROP TABLE IF EXISTS control.user_drive_connections")
    op.execute("ALTER TABLE control.users DROP COLUMN IF EXISTS onboarded_at")
