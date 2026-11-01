"""agent profile: agent_service may read a user's name, roles and departments

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-28

The agent tells the model who it is talking to (name, email, roles, departments) and answers
"what is my role?" from that profile. Column grants only: password_hash and the rest of
control.users stay out of reach, and nothing here is writable.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GRANTS = (
    "SELECT (name) ON control.users",
    "SELECT (id, name) ON control.roles",
    "SELECT (user_id, role_id) ON control.user_roles",
    "SELECT (id, name) ON control.departments",
    "SELECT (user_id, department_id) ON control.user_departments",
)


def upgrade() -> None:
    for grant in GRANTS:
        op.execute(f"GRANT {grant} TO agent_service")


def downgrade() -> None:
    for grant in GRANTS:
        op.execute(f"REVOKE {grant} FROM agent_service")
