"""Admin access preview: GET /admin/users/{id}/access."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from cb_common.models import AuditLog, Policy, Role, User, UserRole
from cb_policy import AccessContext, Principal, SourceGrant
from control_plane.routers.users import access_out
from control_plane.schemas.admin_users import UserAccessOut

MakeUser = Callable[..., Awaitable[tuple[User, dict[str, str]]]]
RANKS = {"public": 0, "internal": 1, "confidential": 2, "restricted": 3}


def test_access_out_sorts_principals_grants_and_levels() -> None:
    ctx = AccessContext(
        user_id=uuid.uuid4(),
        status="active",
        principals=frozenset(
            {
                Principal(type="user", id="b@x.test"),
                Principal(type="anyone", id=""),
                Principal(type="group", id="eng@x.test"),
            }
        ),
        grants=frozenset(
            {
                SourceGrant(source_type="slack", levels=frozenset({"public"})),
                SourceGrant(
                    source_type="google_drive",
                    levels=frozenset({"confidential", "public", "internal"}),
                ),
            }
        ),
    )
    out = access_out(ctx, RANKS)
    assert isinstance(out, UserAccessOut)
    assert out.status == "active"
    assert out.principals == ["anyone:", "group:eng@x.test", "user:b@x.test"]
    assert [g.source_type for g in out.grants] == ["google_drive", "slack"]
    assert out.grants[0].levels == ["public", "internal", "confidential"]


def test_access_out_unknown_levels_sort_last_by_name() -> None:
    ctx = AccessContext(
        user_id=None,
        status="anonymous",
        principals=frozenset(),
        grants=frozenset(
            {SourceGrant(source_type="s", levels=frozenset({"zzz", "aaa", "public"}))}
        ),
    )
    assert access_out(ctx, RANKS).grants[0].levels == ["public", "aaa", "zzz"]


@pytest.fixture
async def member_with_policy(
    app: FastAPI, make_user: MakeUser, admin_headers: dict[str, str]
) -> AsyncIterator[User]:
    role_name = f"acc-role-{uuid.uuid4().hex[:8]}"
    async with app.state.session_factory() as session:
        admin_id = await session.scalar(
            select(User.id)
            .join(UserRole, UserRole.user_id == User.id)
            .join(Role, Role.id == UserRole.role_id)
            .where(Role.name == "admin", User.status == "active")
            .order_by(User.created_at)
        )
        assert admin_id is not None
        role = Role(name=role_name)
        session.add(role)
        await session.flush()
        session.add(
            Policy(
                source_type="google_drive",
                role_id=role.id,
                max_level="internal",
                created_by=admin_id,
            )
        )
        await session.commit()
        role_id = role.id
    user, _ = await make_user(roles=[role_name])
    yield user
    async with app.state.session_factory() as session:
        await session.execute(delete(UserRole).where(UserRole.role_id == role_id))
        await session.execute(delete(Policy).where(Policy.role_id == role_id))
        await session.execute(delete(Role).where(Role.id == role_id))
        await session.commit()


@pytest.mark.integration
async def test_member_cannot_view_access(client: httpx.AsyncClient, make_user: MakeUser) -> None:
    target, headers = await make_user(roles=["member"])
    resp = await client.get(f"/admin/users/{target.id}/access", headers=headers)
    assert resp.status_code == 403


@pytest.mark.integration
async def test_unknown_user_is_404(
    client: httpx.AsyncClient, admin_headers: dict[str, str]
) -> None:
    resp = await client.get(f"/admin/users/{uuid.uuid4()}/access", headers=admin_headers)
    assert resp.status_code == 404


@pytest.mark.integration
async def test_access_preview_grants_and_audit(
    client: httpx.AsyncClient,
    app: FastAPI,
    admin_headers: dict[str, str],
    member_with_policy: User,
) -> None:
    uid = member_with_policy.id
    resp = await client.get(f"/admin/users/{uid}/access", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"status", "principals", "grants"}
    assert body["status"] == "active"
    assert body["principals"] == sorted(body["principals"])
    assert f"user:{member_with_policy.email}" in body["principals"] or body["principals"]
    drive = next(g for g in body["grants"] if g["source_type"] == "google_drive")
    assert {"public", "internal"} <= set(drive["levels"])
    assert "restricted" not in drive["levels"]
    assert [g["source_type"] for g in body["grants"]] == sorted(
        g["source_type"] for g in body["grants"]
    )
    async with app.state.session_factory() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "user.access.view", AuditLog.target_id == str(uid))
        )
    assert count == 1
