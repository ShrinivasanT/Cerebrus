"""Builder against the live Postgres. Setup runs as superuser with unique per-run names."""

from __future__ import annotations

import itertools
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from cb_policy import ANYONE, MAX_GROUP_DEPTH, Principal, build_access_context

pytestmark = pytest.mark.integration

SUPER_URL = os.environ.get("TEST_SUPERUSER_DATABASE_URL")
SEARCH_URL = os.environ.get("TEST_BRAIN_SEARCH_DATABASE_URL")
CP_URL = os.environ.get("TEST_DATABASE_URL")

if not SUPER_URL or not SEARCH_URL:
    pytest.skip(
        "TEST_SUPERUSER_DATABASE_URL / TEST_BRAIN_SEARCH_DATABASE_URL unset",
        allow_module_level=True,
    )


def _async(url: str) -> str:
    for prefix in ("postgresql://", "postgresql+psycopg2://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url


class Env:
    """Creates unique rows through a superuser connection and removes them on cleanup."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.tag = uuid.uuid4().hex[:10]
        self.users: list[uuid.UUID] = []
        self.roles: list[uuid.UUID] = []
        self.depts: list[uuid.UUID] = []
        self.source_types: list[str] = []
        self.group_ids: list[str] = []
        self.creator: uuid.UUID | None = None

    def name(self, base: str) -> str:
        return f"{base}-{self.tag}"

    def email(self, base: str, domain: str | None = None) -> str:
        return f"{base}-{self.tag}@{domain or f'{self.tag}.test'}"

    async def _scalar(self, sql: str, **params: object) -> uuid.UUID:
        async with self.engine.begin() as conn:
            return (await conn.execute(text(sql), params)).scalar_one()  # type: ignore[no-any-return]

    async def _exec(self, sql: str, **params: object) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(text(sql), params)

    async def user(self, base: str, status: str = "active", email: str | None = None) -> uuid.UUID:
        uid = await self._scalar(
            "INSERT INTO control.users (email, status, auth_provider) "
            "VALUES (:e, :s, 'password') RETURNING id",
            e=email if email is not None else self.email(base),
            s=status,
        )
        self.users.append(uid)
        return uid

    async def role(self, base: str) -> uuid.UUID:
        rid = await self._scalar(
            "INSERT INTO control.roles (name) VALUES (:n) RETURNING id", n=self.name(base)
        )
        self.roles.append(rid)
        return rid

    async def dept(self, base: str) -> uuid.UUID:
        did = await self._scalar(
            "INSERT INTO control.departments (name) VALUES (:n) RETURNING id", n=self.name(base)
        )
        self.depts.append(did)
        return did

    async def assign(
        self, user: uuid.UUID, role: uuid.UUID | None = None, dept: uuid.UUID | None = None
    ) -> None:
        if role:
            await self._exec(
                "INSERT INTO control.user_roles (user_id, role_id) VALUES (:u, :r)", u=user, r=role
            )
        if dept:
            await self._exec(
                "INSERT INTO control.user_departments (user_id, department_id) VALUES (:u, :d)",
                u=user,
                d=dept,
            )

    async def policy(
        self,
        source_type: str,
        max_level: str,
        role: uuid.UUID | None = None,
        dept: uuid.UUID | None = None,
    ) -> None:
        if self.creator is None:
            self.creator = await self.user("creator")
        if source_type not in self.source_types:
            self.source_types.append(source_type)
        await self._exec(
            "INSERT INTO control.policies (source_type, role_id, department_id, max_level, "
            "created_by) VALUES (:st, :r, :d, :ml, :c)",
            st=source_type,
            r=role,
            d=dept,
            ml=max_level,
            c=self.creator,
        )

    def source_type(self, base: str = "st") -> str:
        return self.name(base)

    async def member(self, group: str, member_type: str, member_id: str) -> None:
        group = group.lower()
        if group not in self.group_ids:
            self.group_ids.append(group)
        await self._exec(
            "INSERT INTO brain.principal_groups (group_id, member_type, member_id) "
            "VALUES (:g, :t, :m)",
            g=group,
            t=member_type,
            m=member_id,
        )

    async def cleanup(self) -> None:
        async with self.engine.begin() as conn:
            if self.source_types:
                await conn.execute(
                    text("DELETE FROM control.policies WHERE source_type = ANY(:s)"),
                    {"s": self.source_types},
                )
            await conn.execute(
                text("DELETE FROM brain.principal_groups WHERE group_id LIKE :p"),
                {"p": f"%{self.tag}%"},
            )
            await conn.execute(
                text("DELETE FROM control.user_roles WHERE role_id = ANY(:r)"), {"r": self.roles}
            )
            await conn.execute(
                text("DELETE FROM control.user_departments WHERE department_id = ANY(:d)"),
                {"d": self.depts},
            )
            await conn.execute(
                text("DELETE FROM control.roles WHERE id = ANY(:r)"), {"r": self.roles}
            )
            await conn.execute(
                text("DELETE FROM control.departments WHERE id = ANY(:d)"), {"d": self.depts}
            )
            await conn.execute(
                text("DELETE FROM control.users WHERE id = ANY(:u)"), {"u": self.users}
            )


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    assert SUPER_URL
    engine = create_async_engine(_async(SUPER_URL))
    e = Env(engine)
    try:
        yield e
    finally:
        await e.cleanup()
        await engine.dispose()


@asynccontextmanager
async def search_session(url: str | None = SEARCH_URL) -> AsyncIterator[AsyncSession]:
    assert url
    engine = create_async_engine(_async(url))
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


async def ctx_for(user: uuid.UUID | None):  # type: ignore[no-untyped-def]
    async with search_session() as s:
        return await build_access_context(s, user)


def levels(ctx, source_type: str) -> set[str]:  # type: ignore[no-untyped-def]
    return {lv for g in ctx.grants if g.source_type == source_type for lv in g.levels}


def groups(ctx) -> set[str]:  # type: ignore[no-untyped-def]
    return {p.id for p in ctx.principals if p.type == "group"}


async def test_anonymous_with_everyone_policy(env: Env) -> None:
    st = env.source_type()
    await env.policy(st, "internal")  # everyone policy; rank above public
    ctx = await ctx_for(None)
    assert ctx.status == "anonymous"
    assert ctx.user_id is None
    assert ctx.principals == {ANYONE}
    assert levels(ctx, st) == {"public"}


async def test_anonymous_without_everyone_policy(env: Env) -> None:
    st = env.source_type()
    role = await env.role("r")
    await env.policy(st, "restricted", role=role)  # not an everyone policy
    ctx = await ctx_for(None)
    assert levels(ctx, st) == set()


async def test_unknown_user(env: Env) -> None:
    uid = uuid.uuid4()
    ctx = await ctx_for(uid)
    assert ctx.status == "unknown"
    assert ctx.user_id == uid
    assert ctx.is_empty


async def test_pending_and_disabled(env: Env) -> None:
    pending = await env.user("p", "pending")
    disabled = await env.user("d", "disabled")
    st = env.source_type()
    await env.policy(st, "restricted")
    p = await ctx_for(pending)
    d = await ctx_for(disabled)
    assert (p.status, d.status) == ("pending", "disabled")
    assert p.is_empty and d.is_empty
    assert not p.principals and not d.principals


async def test_role_only_department_only_and_both(env: Env) -> None:
    role, dept = await env.role("r"), await env.dept("d")
    other_role = await env.role("r2")
    st_role, st_dept, st_both = (
        env.source_type("role"),
        env.source_type("dept"),
        env.source_type("both"),
    )
    await env.policy(st_role, "confidential", role=role)
    await env.policy(st_dept, "internal", dept=dept)
    await env.policy(st_both, "restricted", role=role, dept=dept)
    await env.policy(st_both, "public", role=other_role)

    only_role = await env.user("a")
    await env.assign(only_role, role=role)
    only_dept = await env.user("b")
    await env.assign(only_dept, dept=dept)
    both = await env.user("c")
    await env.assign(both, role=role, dept=dept)

    c1, c2, c3 = await ctx_for(only_role), await ctx_for(only_dept), await ctx_for(both)
    assert levels(c1, st_role) == {"public", "internal", "confidential"}
    assert levels(c1, st_dept) == set()
    assert levels(c1, st_both) == set()
    assert levels(c2, st_dept) == {"public", "internal"}
    assert levels(c2, st_role) == set()
    assert levels(c3, st_both) == {"public", "internal", "confidential", "restricted"}
    assert levels(c3, st_role) == {"public", "internal", "confidential"}
    assert levels(c3, st_dept) == {"public", "internal"}


async def test_no_policy_no_grant(env: Env) -> None:
    uid = await env.user("a")
    st = env.source_type()
    ctx = await ctx_for(uid)
    assert ctx.status == "active"
    assert levels(ctx, st) == set()


async def test_multiple_policies_take_max_rank(env: Env) -> None:
    role = await env.role("r")
    st = env.source_type()
    await env.policy(st, "public")
    await env.policy(st, "confidential", role=role)
    await env.policy(st, "internal", role=role)
    uid = await env.user("a")
    await env.assign(uid, role=role)
    ctx = await ctx_for(uid)
    assert levels(ctx, st) == {"public", "internal", "confidential"}


async def test_nested_groups_three_deep(env: Env) -> None:
    email = env.email("Ann")
    uid = await env.user("x", email=email)
    g1, g2, g3 = (f"g{i}-{env.tag}@x.test" for i in (1, 2, 3))
    await env.member(g1, "user", email.upper())
    await env.member(g2, "group", g1.upper())
    await env.member(g3, "group", g2)
    ctx = await ctx_for(uid)
    assert groups(ctx) == {g1, g2, g3}


async def test_group_cycle_terminates(env: Env) -> None:
    email = env.email("cyc")
    uid = await env.user("x", email=email)
    a, b = f"a-{env.tag}@x.test", f"b-{env.tag}@x.test"
    await env.member(a, "user", email)
    await env.member(b, "group", a)
    await env.member(a, "group", b)
    ctx = await ctx_for(uid)
    assert groups(ctx) == {a, b}


async def test_depth_cap(env: Env) -> None:
    email = env.email("deep")
    uid = await env.user("x", email=email)
    chain = [f"d{i}-{env.tag}@x.test" for i in range(MAX_GROUP_DEPTH + 3)]
    await env.member(chain[0], "user", email)
    for lower, upper in itertools.pairwise(chain):
        await env.member(upper, "group", lower)
    ctx = await ctx_for(uid)
    assert groups(ctx) == set(chain[:MAX_GROUP_DEPTH])


async def test_email_case_insensitive(env: Env) -> None:
    uid = await env.user("x", email=f"MiXed-{env.tag}@Example.TEST")
    lowered = f"mixed-{env.tag}@example.test"
    g = f"g-{env.tag}@x.test"
    await env.member(g, "user", lowered.upper())
    ctx = await ctx_for(uid)
    assert Principal(type="user", id=lowered) in ctx.principals
    assert Principal(type="domain", id="example.test") in ctx.principals
    assert ANYONE in ctx.principals
    assert groups(ctx) == {g}


async def test_no_at_no_domain_principal(env: Env) -> None:
    uid = await env.user("x", email=f"noat-{env.tag}")
    ctx = await ctx_for(uid)
    assert {p.type for p in ctx.principals} == {"user", "anyone"}


async def test_control_plane_role_works(env: Env) -> None:
    if not CP_URL:
        pytest.skip("TEST_DATABASE_URL unset")
    st = env.source_type()
    await env.policy(st, "internal")
    email = env.email("cp")
    uid = await env.user("x", email=email)
    g = f"g-{env.tag}@x.test"
    await env.member(g, "user", email)
    async with search_session(CP_URL) as s:
        ctx = await build_access_context(s, uid)
    assert groups(ctx) == {g}
    assert levels(ctx, st) == {"public", "internal"}
