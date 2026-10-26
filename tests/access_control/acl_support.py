"""Shared machinery for the access-control suite (see ``conftest.py`` for the design).

Nothing here talks to a real LLM, Google or Docker. A *world* is one indexed copy of the demo
corpus: a uniquely-named brain source whose type is a run-unique alias of ``google_drive``,
run-unique group addresses, and the alias-type policies. Personas (users) are shared by worlds.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from brain import jobs, pipeline
from brain.access import ChunkHit, apply_access_context, secure_search
from brain.db import make_engine, make_session_factory
from brain.embedding import FakeEmbedder
from brain.pipeline import PipelineContext, Publisher, SourceInfo
from brain.settings import BrainSettings
from brain.storage import InMemoryStore
from cb_common.db import create_engine, create_session_factory
from cb_common.queue import MessageEnvelope
from cb_connectors import registry
from cb_connectors.google_drive import FakeDriveClient, GoogleDriveConnector
from cb_policy import AccessContext, build_access_context

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = REPO_ROOT / "infra" / "demo" / "drive"
DEMO_MANIFEST = DEMO_DIR / "manifest.json"

# Marks every module applies: integration, and one event loop for the whole session so the
# session-scoped fixtures (engines, indexed world) can be shared across test modules.
SUITE_MARKS = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

# The contract's demo source config (phase-3-execution.md, "Demo").
DEMO_CONFIG: dict[str, Any] = {
    "default_level": "internal",
    "folder_rules": [
        {"folder_id": "fld_hr", "level": "confidential"},
        {"folder_id": "fld_payroll", "level": "restricted"},
        {"folder_id": "fld_public", "level": "public"},
    ],
}

SENTINEL = "ZQX-RESTRICTED-7731"

ROBOT = "doc_robot_arm"
ONBOARD = "docx_onboarding"
Q3 = "slides_q3_roadmap"
SALARY = "sheet_salary_bands"
PRESS = "pdf_press_kit"
LINK_ONLY = "txt_link_only_notes"
VENDOR = "pdf_vendor_contract"
INDEXED = {ROBOT, ONBOARD, Q3, SALARY, PRESS, LINK_ONLY, VENDOR}
SKIPPED = {"png_logo", "form_feedback"}
NEVER_VISIBLE = {LINK_ONLY, VENDOR, "png_logo", "form_feedback", "doc_old_draft"}

LEVELS = {
    ROBOT: "internal",
    ONBOARD: "internal",
    Q3: "internal",
    LINK_ONLY: "internal",
    VENDOR: "internal",
    PRESS: "public",
    SALARY: "restricted",
}

# Plan section 9: the oracle.
VISIBLE: dict[str, set[str]] = {
    "alice": {ROBOT, Q3, ONBOARD, PRESS},
    "bob": {ROBOT, Q3, ONBOARD, PRESS},
    "harry": {ONBOARD, PRESS},
    "cfo": {ONBOARD, PRESS, SALARY},
    "dave": {ONBOARD, PRESS},
    "eve": {PRESS},
    "nora": {PRESS},
    "pat": set(),
    "anonymous": {PRESS},
}

# One query per document, built from its title words.
TARGETED: dict[str, str] = {
    ROBOT: "robot arm design gripper torque",
    ONBOARD: "onboarding guide new hire",
    Q3: "Q3 roadmap",
    SALARY: "salary bands compensation",
    PRESS: "press kit",
    LINK_ONLY: "link only notes",
    VENDOR: "vendor contract",
}
BROAD = " ".join(
    [
        "robot arm gripper torque",
        "onboarding guide",
        "Q3 roadmap",
        "salary bands",
        "press kit",
        "link only notes",
        "vendor contract",
        SENTINEL,
    ]
)


@dataclass(frozen=True)
class PersonaSpec:
    email: str
    role: str | None
    department: str | None
    status: str


PERSONAS: dict[str, PersonaSpec] = {
    "alice": PersonaSpec("alice@demo.test", "member", "Engineering", "active"),
    "bob": PersonaSpec("bob@demo.test", "member", "Engineering", "active"),
    "harry": PersonaSpec("harry@demo.test", "member", "HR", "active"),
    "cfo": PersonaSpec("cfo@demo.test", "member", "Finance", "active"),
    "dave": PersonaSpec("dave@demo.test", "member", None, "active"),
    "eve": PersonaSpec("eve@outside.test", "member", None, "active"),
    "nora": PersonaSpec("nora@demo.test", None, None, "active"),
    "pat": PersonaSpec("pat@demo.test", "member", "Engineering", "disabled"),
}
DEPARTMENTS = ("Engineering", "HR", "Finance")


# --- the database -------------------------------------------------------------------------------


def required_urls() -> dict[str, str]:
    """The three URLs the suite needs, or a skip. (control_plane's URL is optional.)"""
    names = (
        "TEST_BRAIN_DATABASE_URL",
        "TEST_BRAIN_SEARCH_DATABASE_URL",
        "TEST_SUPERUSER_DATABASE_URL",
    )
    urls = {n: os.environ.get(n, "") for n in names}
    missing = [n for n, v in urls.items() if not v]
    if missing:
        pytest.skip(f"{', '.join(missing)} not set")
    return urls


@dataclass(frozen=True)
class Planted:
    """Entities planted by the suite: two only in salary_bands, two in the public press kit."""

    board: str
    lead: str
    press_a: str
    press_b: str


@dataclass
class Env:
    """Run-scoped state shared by every test: engines, personas, the created-row ledger."""

    run: str
    urls: dict[str, str]
    super_engine: AsyncEngine
    search_engine: AsyncEngine
    search_factory: async_sessionmaker[AsyncSession]
    users: dict[str, uuid.UUID] = field(default_factory=dict)
    unknown_id: uuid.UUID = field(default_factory=uuid.uuid4)
    admin_id: uuid.UUID | None = None
    member_role_id: uuid.UUID | None = None
    dept_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    # What this run created (and so the only things it may delete).
    created_users: list[uuid.UUID] = field(default_factory=list)
    created_depts: list[uuid.UUID] = field(default_factory=list)
    created_role: uuid.UUID | None = None
    # Searches embed queries with their own embedder so ingestion counts stay meaningful.
    query_embedder: FakeEmbedder = field(default_factory=FakeEmbedder)

    def user_id(self, persona: str) -> uuid.UUID | None:
        if persona == "anonymous":
            return None
        if persona == "unknown":
            return self.unknown_id
        return self.users[persona]

    async def _one(self, sql: str, **params: Any) -> Any:
        async with self.super_engine.begin() as conn:
            return (await conn.execute(text(sql), params)).scalar_one_or_none()

    async def _exec(self, sql: str, **params: Any) -> None:
        async with self.super_engine.begin() as conn:
            await conn.execute(text(sql), params)

    # --- personas --------------------------------------------------------------------------------

    async def seed_personas(self) -> None:
        """Reuse existing demo users untouched; create (and remember) the missing ones."""
        self.member_role_id = await self._one("SELECT id FROM control.roles WHERE name = 'member'")
        if self.member_role_id is None:
            self.member_role_id = await self._one(
                "INSERT INTO control.roles (name, description) "
                "VALUES ('member', 'acltest') RETURNING id"
            )
            self.created_role = self.member_role_id
        for name in DEPARTMENTS:
            found = await self._one("SELECT id FROM control.departments WHERE name = :n", n=name)
            if found is None:
                found = await self._one(
                    "INSERT INTO control.departments (name) VALUES (:n) RETURNING id", n=name
                )
                self.created_depts.append(found)
            self.dept_ids[name] = found

        for name, spec in PERSONAS.items():
            existing = await self._one(
                "SELECT id FROM control.users WHERE email = :e", e=spec.email
            )
            if existing is not None:
                await self._check_existing(name, spec, existing)
                self.users[name] = existing
                continue
            created = await self._one(
                "INSERT INTO control.users (email, name, status, auth_provider) "
                "VALUES (:e, :n, :s, 'password') RETURNING id",
                e=spec.email,
                n=f"acltest {name}",
                s=spec.status,
            )
            self.created_users.append(created)
            self.users[name] = created
            if spec.role is not None:
                await self._exec(
                    "INSERT INTO control.user_roles (user_id, role_id) VALUES (:u, :r)",
                    u=created,
                    r=self.member_role_id,
                )
            if spec.department is not None:
                await self._exec(
                    "INSERT INTO control.user_departments (user_id, department_id) VALUES (:u, :d)",
                    u=created,
                    d=self.dept_ids[spec.department],
                )
        # The author of the alias-type policies; a user this run owns.
        self.admin_id = await self._one(
            "INSERT INTO control.users (email, name, status, auth_provider) "
            "VALUES (:e, 'acltest admin', 'active', 'password') RETURNING id",
            e=f"acltest-admin-{self.run}@demo.test",
        )
        assert self.admin_id is not None
        self.created_users.append(self.admin_id)

    async def _check_existing(self, name: str, spec: PersonaSpec, user_id: uuid.UUID) -> None:
        """A pre-existing user is never modified, so it must already match the persona."""
        async with self.super_engine.begin() as conn:
            status = (
                await conn.execute(
                    text("SELECT status FROM control.users WHERE id = :u"), {"u": user_id}
                )
            ).scalar_one()
            roles = {
                r[0]
                for r in await conn.execute(
                    text(
                        "SELECT r.name FROM control.user_roles ur "
                        "JOIN control.roles r ON r.id = ur.role_id WHERE ur.user_id = :u"
                    ),
                    {"u": user_id},
                )
            }
            depts = {
                r[0]
                for r in await conn.execute(
                    text(
                        "SELECT d.name FROM control.user_departments ud "
                        "JOIN control.departments d ON d.id = ud.department_id "
                        "WHERE ud.user_id = :u"
                    ),
                    {"u": user_id},
                )
            }
        expected = (
            spec.status,
            {spec.role} if spec.role else set(),
            {spec.department} if spec.department else set(),
        )
        if (status, roles, depts) != expected:
            pytest.fail(
                f"pre-existing user {spec.email} does not match persona {name!r} "
                f"(status={status}, roles={sorted(roles)}, departments={sorted(depts)}); "
                "the suite never modifies existing users - fix or remove it",
                pytrace=False,
            )

    async def create_policies(self, source_type: str) -> None:
        """member -> internal, HR -> confidential, Finance -> restricted, everyone -> public."""
        rows = [
            (self.member_role_id, None, "internal"),
            (None, self.dept_ids["HR"], "confidential"),
            (None, self.dept_ids["Finance"], "restricted"),
            (None, None, "public"),
        ]
        for role_id, dept_id, level in rows:
            await self._exec(
                "INSERT INTO control.policies "
                "(source_type, role_id, department_id, max_level, created_by) "
                "VALUES (:t, :r, :d, :l, :c)",
                t=source_type,
                r=role_id,
                d=dept_id,
                l=level,
                c=self.admin_id,
            )

    async def delete_policies(self, source_type: str) -> None:
        await self._exec("DELETE FROM control.policies WHERE source_type = :t", t=source_type)

    async def close(self) -> None:
        """Delete only what this run created."""
        for user_id in self.created_users:
            await self._exec("DELETE FROM control.users WHERE id = :u", u=user_id)
        for dept_id in self.created_depts:
            await self._exec("DELETE FROM control.departments WHERE id = :d", d=dept_id)
        if self.created_role is not None:
            await self._exec("DELETE FROM control.roles WHERE id = :r", r=self.created_role)
        await self.search_engine.dispose()
        await self.super_engine.dispose()


async def make_env() -> Env:
    urls = required_urls()
    super_engine = create_engine(urls["TEST_SUPERUSER_DATABASE_URL"])
    search_engine = create_engine(urls["TEST_BRAIN_SEARCH_DATABASE_URL"])
    env = Env(
        run=uuid.uuid4().hex[:8],
        urls=urls,
        super_engine=super_engine,
        search_engine=search_engine,
        search_factory=create_session_factory(search_engine),
    )
    try:
        await env.seed_personas()
    except BaseException:
        await env.close()
        raise
    return env


# --- a world: one indexed copy of the demo corpus -------------------------------------------------


class _Recorder(Publisher):
    def __init__(self) -> None:
        self.pending: list[MessageEnvelope] = []

    async def publish(self, envelope: MessageEnvelope) -> None:
        self.pending.append(envelope)


@dataclass
class World:
    """A uniquely-named test source of an alias connector type, fully indexed and group-synced."""

    env: Env
    alias: str  # source_type, e.g. google_drive_acltest_ab12cd34
    suffix: str
    source_id: uuid.UUID
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    ctx: PipelineContext
    recorder: _Recorder
    embedder: FakeEmbedder
    work_dir: Path
    manifest: dict[str, Any]
    holder: dict[str, FakeDriveClient]
    group_ids: list[str]
    entity_names: list[str] = field(default_factory=list)

    @property
    def client(self) -> FakeDriveClient:
        return self.holder["client"]

    def group(self, short: str) -> str:
        return f"{short}-{self.suffix}@demo.test"

    # --- driving the pipeline --------------------------------------------------------------------

    async def drain(self, max_jobs: int = 1000) -> int:
        processed = 0
        while self.recorder.pending:
            await jobs.handle_envelope(self.ctx, self.recorder.pending.pop(0))
            processed += 1
            assert processed <= max_jobs, "job loop did not settle"
        return processed

    async def poll(self) -> None:
        await pipeline.poll_changes(self.ctx, self.source_id)
        await self.drain()

    async def sync_groups(self) -> None:
        await pipeline.sync_groups(self.ctx, self.source_id)

    async def reclassify(self) -> None:
        await pipeline.reclassify(self.ctx, self.source_id)

    def swap_manifest(self, mutate: Any) -> None:
        """Point group sync at a copy of the manifest changed by ``mutate(dict)``."""
        data = json.loads(json.dumps(self.manifest))
        mutate(data)
        path = self.work_dir / "manifest_alt.json"
        path.write_text(json.dumps(data))
        self.holder["client"] = FakeDriveClient(path)

    # --- reading the database as brain_worker ----------------------------------------------------

    async def statuses(self) -> dict[str, str]:
        async with self.session_factory() as session:
            result = await session.execute(
                text("SELECT external_id, status FROM brain.documents WHERE source_id = :s"),
                {"s": self.source_id},
            )
            return {r[0]: r[1] for r in result.all()}

    async def doc_ids(self) -> dict[str, uuid.UUID]:
        async with self.session_factory() as session:
            result = await session.execute(
                text("SELECT external_id, id FROM brain.documents WHERE source_id = :s"),
                {"s": self.source_id},
            )
            return {r[0]: r[1] for r in result.all()}

    async def level(self, external_id: str) -> str:
        async with self.session_factory() as session:
            result = await session.execute(
                text(
                    "SELECT classification_level FROM brain.documents "
                    "WHERE source_id = :s AND external_id = :e"
                ),
                {"s": self.source_id, "e": external_id},
            )
            return str(result.scalar_one())

    async def chunk_ids(self, external_id: str) -> list[uuid.UUID]:
        async with self.session_factory() as session:
            result = await session.execute(
                text(
                    "SELECT c.id FROM brain.chunks c "
                    "JOIN brain.documents d ON d.id = c.document_id "
                    "WHERE d.source_id = :s AND d.external_id = :e ORDER BY c.ordinal"
                ),
                {"s": self.source_id, "e": external_id},
            )
            return [r[0] for r in result.all()]

    async def set_config(self, config: dict[str, Any]) -> None:
        async with self.session_factory() as session, session.begin():
            await session.execute(
                text("UPDATE brain.sources SET config = CAST(:c AS jsonb) WHERE id = :s"),
                {"c": json.dumps(config), "s": self.source_id},
            )

    # --- searching as brain_search ---------------------------------------------------------------

    async def context(self, persona: str) -> AccessContext:
        async with self.env.search_factory() as session, session.begin():
            return await build_access_context(session, self.env.user_id(persona))

    async def search(
        self,
        persona: str,
        query: str,
        *,
        limit: int = 20,
        scope: bool = True,
    ) -> list[ChunkHit]:
        """``secure_search`` as brain_search; ``scope`` restricts to this world's source type."""
        async with self.env.search_factory() as session, session.begin():
            ctx = await build_access_context(session, self.env.user_id(persona))
            return await secure_search(
                session,
                self.env.query_embedder,
                ctx,
                query,
                source_types=[self.alias] if scope else None,
                limit=limit,
            )

    async def visible(self, persona: str) -> set[str]:
        return {h.external_id for h in await self.search(persona, BROAD)}

    async def raw_select(self, persona: str, sql: str, **params: Any) -> list[Any]:
        """A raw SELECT as brain_search with ``persona``'s context applied."""
        async with self.env.search_factory() as session, session.begin():
            ctx = await build_access_context(session, self.env.user_id(persona))
            await apply_access_context(session, ctx)
            return list((await session.execute(text(sql), params)).all())

    # --- cleanup ---------------------------------------------------------------------------------

    async def close(self) -> None:
        statements = [
            "DELETE FROM brain.chunks WHERE document_id IN "
            "(SELECT id FROM brain.documents WHERE source_id = :s)",
            "DELETE FROM brain.document_acl WHERE document_id IN "
            "(SELECT id FROM brain.documents WHERE source_id = :s)",
            "DELETE FROM brain.documents WHERE source_id = :s",
            "DELETE FROM brain.drive_folders WHERE source_id = :s",
            "DELETE FROM brain.drive_watch_channels WHERE source_id = :s",
            "DELETE FROM brain.source_sync_state WHERE source_id = :s",
            "DELETE FROM brain.sources WHERE id = :s",
        ]
        async with self.engine.begin() as conn:
            for stmt in statements:  # chunk deletes cascade to mentions and edges
                await conn.execute(text(stmt), {"s": self.source_id})
            for name in self.entity_names:
                await conn.execute(text("DELETE FROM brain.entities WHERE name = :n"), {"n": name})
            for group in self.group_ids:
                await conn.execute(
                    text("DELETE FROM brain.principal_groups WHERE group_id = :g"), {"g": group}
                )
        await self.env.delete_policies(self.alias)
        await self.engine.dispose()
        registry._classes.pop(self.alias, None)
        shutil.rmtree(self.work_dir, ignore_errors=True)


def _brain_settings(url: str) -> BrainSettings:
    return BrainSettings(
        app_env="test",
        database_url=url,
        rabbitmq_url=os.environ.get("TEST_RABBITMQ_URL") or "amqp://unused:unused@127.0.0.1:1/",
        minio_root_user="test",
        minio_root_password="test",
        embeddings_backend="fake",
        google_drive_mode="fake",
        demo_drive_manifest=DEMO_MANIFEST,
        demo_drive_state=None,
        entity_extraction_enabled=False,
    )


async def build_world(env: Env, *, drain_groups: bool = True) -> World:
    """Index the demo corpus into a new alias-type source, then sync groups."""
    suffix = uuid.uuid4().hex[:8]
    alias = f"google_drive_acltest_{suffix}"

    # Run-unique group addresses isolate brain.principal_groups from real data and other worlds.
    raw = DEMO_MANIFEST.read_text()
    group_ids = []
    for short in ("eng", "robotics", "hr"):
        old, new = f"{short}@demo.test", f"{short}-{suffix}@demo.test"
        raw = raw.replace(f'"{old}"', f'"{new}"')
        group_ids.append(new)
    work_dir = Path(tempfile.mkdtemp(prefix="acltest-"))
    shutil.copytree(DEMO_DIR / "files", work_dir / "files")
    (work_dir / "manifest.json").write_text(raw)
    manifest = json.loads(raw)
    holder = {"client": FakeDriveClient(work_dir / "manifest.json")}

    class AliasDriveConnector(GoogleDriveConnector):
        name: ClassVar[str] = alias

    registry.register(AliasDriveConnector)

    def resolver(source: SourceInfo) -> GoogleDriveConnector:
        return AliasDriveConnector(source.config, holder["client"])

    settings = _brain_settings(env.urls["TEST_BRAIN_DATABASE_URL"])
    engine = make_engine(settings)
    factory = make_session_factory(engine)
    recorder = _Recorder()
    embedder = FakeEmbedder()
    ctx = PipelineContext(
        session_factory=factory,
        engine=engine,
        resolve_connector=resolver,
        embedder=embedder,
        extractor=None,
        store=InMemoryStore(),
        publisher=recorder,
        settings=settings,
    )
    async with factory() as session, session.begin():
        result = await session.execute(
            text(
                "INSERT INTO brain.sources (type, name, config, enabled) "
                "VALUES (:t, :n, CAST(:c AS jsonb), true) RETURNING id"
            ),
            {"t": alias, "n": f"acltest-{suffix}", "c": json.dumps(DEMO_CONFIG)},
        )
        source_id = result.scalar_one()

    world = World(
        env, alias, suffix, source_id, engine, factory, ctx, recorder, embedder, work_dir,
        manifest, holder, group_ids,
    )  # fmt: skip
    try:
        await env.create_policies(alias)
        await pipeline.backfill(ctx, source_id)
        await world.drain()
        if drain_groups:
            await world.sync_groups()
        statuses = await world.statuses()
        indexed = {k for k, v in statuses.items() if v == "indexed"}
        assert indexed == INDEXED, f"unexpected demo indexing result: {statuses}"
    except BaseException:
        await world.close()
        raise
    return world


# --- brain-api over ASGI ------------------------------------------------------------------------


@dataclass
class Api:
    client: httpx.AsyncClient
    token: str

    async def post(
        self, path: str, body: dict[str, Any], *, token: str | None = "default"
    ) -> httpx.Response:
        headers = {}
        if token == "default":
            headers["Authorization"] = f"Bearer {self.token}"
        elif token is not None:
            headers["Authorization"] = f"Bearer {token}"
        return await self.client.post(path, json=body, headers=headers)

    async def search(
        self,
        env: Env,
        persona: str,
        query: str,
        *,
        source_types: list[str] | None,
        limit: int = 20,
    ) -> httpx.Response:
        body: dict[str, Any] = {
            "user_id": _uid(env.user_id(persona)),
            "query": query,
            "limit": limit,
        }
        if source_types is not None:
            body["source_types"] = source_types
        return await self.post("/v1/search", body)


def _uid(user_id: uuid.UUID | None) -> str | None:
    return None if user_id is None else str(user_id)


def user_body(env: Env, persona: str) -> str | None:
    return _uid(env.user_id(persona))


def external_ids(response: httpx.Response) -> set[str]:
    assert response.status_code == 200, response.text
    return {r["external_id"] for r in response.json()["results"]}


def make_api(env: Env) -> Api:
    """``create_app`` with a test token, the FakeEmbedder and a brain_search session factory."""
    token = os.environ.get("TEST_BRAIN_API_TOKEN") or f"acltest-{uuid.uuid4().hex}"
    main = importlib.import_module("brain_api.main")
    try:
        settings_cls = importlib.import_module("brain_api.settings").BrainApiSettings
    except ImportError:
        settings_cls = main.BrainApiSettings
    settings = settings_cls(
        app_env="test",
        database_url=env.urls["TEST_BRAIN_SEARCH_DATABASE_URL"],
        rabbitmq_url="amqp://unused:unused@127.0.0.1:1/",
        brain_api_token=token,
        embeddings_backend="fake",
    )
    app = main.create_app(settings, embedder=FakeEmbedder(), session_factory=env.search_factory)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://brain-api.test"
    )
    return Api(client, token)
