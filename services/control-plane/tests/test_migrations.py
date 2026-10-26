"""Integration tests for the Alembic migrations (need the Postgres from `make up`)."""

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
CONFIGS = [
    ROOT / "services/control-plane/alembic.ini",
    ROOT / "infra/postgres/migrations/brain/alembic.ini",
]


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} not set")
    return value


@pytest.fixture
def migrator_url() -> str:
    return _require("TEST_MIGRATIONS_DATABASE_URL")


@pytest.fixture
def app_url() -> str:
    return _require("TEST_DATABASE_URL")


def _alembic(config: Path, url: str, *args: str) -> None:
    env = {**os.environ, "MIGRATIONS_DATABASE_URL": url}
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(config), *args],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def _upgrade_all(url: str) -> None:
    for config in CONFIGS:
        _alembic(config, url, "upgrade", "head")


@pytest.fixture
async def migrator(migrator_url: str) -> AsyncIterator[asyncpg.Connection]:
    _upgrade_all(migrator_url)
    conn = await asyncpg.connect(_plain(migrator_url))
    try:
        yield conn
    finally:
        await conn.close()


async def test_migrations_up_down_up(migrator_url: str) -> None:
    _upgrade_all(migrator_url)
    for config in reversed(CONFIGS):
        _alembic(config, migrator_url, "downgrade", "base")
    conn = await asyncpg.connect(_plain(migrator_url))
    try:
        left = await conn.fetchval(
            "SELECT count(*) FROM pg_tables WHERE schemaname IN ('control', 'brain') "
            "AND tablename NOT LIKE 'alembic_version%'"
        )
        assert left == 0
    finally:
        await conn.close()
    _upgrade_all(migrator_url)
    conn = await asyncpg.connect(_plain(migrator_url))
    try:
        levels = await conn.fetch("SELECT name, rank FROM control.classification_levels")
        assert {r["name"]: r["rank"] for r in levels} == {
            "public": 0,
            "internal": 1,
            "confidential": 2,
            "restricted": 3,
        }
        roles = await conn.fetch("SELECT name FROM control.roles")
        assert {r["name"] for r in roles} == {"admin", "member"}
    finally:
        await conn.close()


async def test_rls_denies_all_rows_on_chunks(migrator: asyncpg.Connection) -> None:
    flags = await migrator.fetchrow(
        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
        "WHERE oid = 'brain.chunks'::regclass"
    )
    assert flags is not None
    assert flags["relrowsecurity"] and flags["relforcerowsecurity"]

    tr = migrator.transaction()
    await tr.start()
    try:
        # Inserting is rejected too: the placeholder policy has no WITH CHECK clause, so it
        # falls back to USING (false). Insert as table owner is subject to FORCE RLS.
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await migrator.execute(
                "WITH s AS (INSERT INTO brain.sources (type, name) VALUES ('t', 'n') "
                "RETURNING id), "
                "d AS (INSERT INTO brain.documents (source_id, external_id, classification_level) "
                "SELECT id, 'x', 'public' FROM s RETURNING id) "
                "INSERT INTO brain.chunks (document_id, ordinal, text) SELECT id, 0, 'hi' FROM d"
            )
    finally:
        await tr.rollback()
    assert await migrator.fetchval("SELECT count(*) FROM brain.chunks") == 0


RLS_TABLES = ("brain.chunks", "brain.documents", "brain.document_acl")


async def test_rls_hides_existing_rows_without_current_user(
    migrator: asyncpg.Connection,
) -> None:
    """Rows that exist are invisible to the (forced-RLS) table owner, even with a user id set."""
    super_url = _require("TEST_SUPERUSER_DATABASE_URL")
    suffix = uuid.uuid4().hex[:8]
    sup = await asyncpg.connect(_plain(super_url))
    source_id: uuid.UUID | None = None
    try:
        source_id = await sup.fetchval(
            "INSERT INTO brain.sources (type, name) VALUES ('pytest', $1) RETURNING id",
            f"pytest-rls-{suffix}",
        )
        doc_id = await sup.fetchval(
            "INSERT INTO brain.documents (source_id, external_id, classification_level) "
            "VALUES ($1, $2, 'public') RETURNING id",
            source_id,
            f"rls-{suffix}",
        )
        await sup.execute(
            "INSERT INTO brain.chunks (document_id, ordinal, text) VALUES ($1, 0, 'hello')", doc_id
        )
        await sup.execute(
            "INSERT INTO brain.document_acl (document_id, principal_type) VALUES ($1, 'anyone')",
            doc_id,
        )
        # Superuser bypasses RLS, so the rows really exist.
        for table in RLS_TABLES:
            assert await sup.fetchval(f"SELECT count(*) FROM {table}") >= 1, table

        # cb_migrator owns the tables; FORCE RLS applies to it too. No setting: zero rows.
        for table in RLS_TABLES:
            assert await migrator.fetchval(f"SELECT count(*) FROM {table}") == 0, table
        # A user id does not help: the placeholder policy denies everything (TODO(phase-3)).
        tr = migrator.transaction()
        await tr.start()
        try:
            await migrator.execute(f"SET LOCAL app.current_user_id = '{uuid.uuid4()}'")
            for table in RLS_TABLES:
                assert await migrator.fetchval(f"SELECT count(*) FROM {table}") == 0, table
        finally:
            await tr.rollback()
    finally:
        try:
            if source_id is not None:
                # documents -> chunks/acl cascade
                await sup.execute("DELETE FROM brain.documents WHERE source_id = $1", source_id)
                await sup.execute("DELETE FROM brain.sources WHERE id = $1", source_id)
        finally:
            await sup.close()


async def test_audit_log_is_append_only_for_control_plane(
    migrator: asyncpg.Connection, app_url: str
) -> None:
    user_id = await migrator.fetchval(
        "INSERT INTO control.users (email, auth_provider) "
        "VALUES ('audit-test@example.com', 'password') "
        "RETURNING id"
    )
    app = await asyncpg.connect(_plain(app_url))
    try:
        await app.execute(
            "INSERT INTO control.audit_log (actor_user_id, action) VALUES ($1, 'test')", user_id
        )
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.execute("UPDATE control.audit_log SET action = 'x'")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.execute("DELETE FROM control.audit_log")
    finally:
        await app.close()
        await migrator.execute("DELETE FROM control.audit_log WHERE action = 'test'")
        await migrator.execute("DELETE FROM control.users WHERE id = $1", user_id)
