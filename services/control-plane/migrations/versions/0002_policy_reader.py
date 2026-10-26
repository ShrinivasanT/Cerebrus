"""policy reader: brain_search may read what the Policy Module needs from `control`

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Whole tables the Policy Module reads to build an AccessContext.
READ_TABLES = [
    "user_roles",
    "roles",
    "user_departments",
    "departments",
    "policies",
    "classification_levels",
]
# control.users is column-limited: never password_hash.
USER_COLUMNS = "id, email, status"


def _role_exists(name: str) -> bool:
    row = op.get_bind().exec_driver_sql(f"SELECT 1 FROM pg_roles WHERE rolname = '{name}'").first()
    return row is not None


def upgrade() -> None:
    if not _role_exists("brain_search"):
        raise RuntimeError(
            "database role brain_search missing; run the db-roles service "
            "(infra/postgres/bootstrap/roles.sh) before migrating"
        )
    for table in READ_TABLES:
        op.execute(f"GRANT SELECT ON control.{table} TO brain_search")
    op.execute(f"GRANT SELECT ({USER_COLUMNS}) ON control.users TO brain_search")


def downgrade() -> None:
    if not _role_exists("brain_search"):
        return
    for table in READ_TABLES:
        op.execute(f"REVOKE SELECT ON control.{table} FROM brain_search")
    op.execute(f"REVOKE SELECT ({USER_COLUMNS}) ON control.users FROM brain_search")
