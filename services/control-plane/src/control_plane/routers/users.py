"""Admin user management: list, create, approve, disable, assign roles and departments."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.models import ClassificationLevel, Department, Role, User, UserDepartment, UserRole
from cb_policy import AccessContext, build_access_context
from control_plane.audit import record_audit
from control_plane.auth_service import revoke_all_refresh_tokens
from control_plane.deps import ADMIN_ROLE, AdminUser, SessionDep, require_admin
from control_plane.schemas.admin_users import (
    DepartmentsSet,
    PasswordSet,
    RolesSet,
    SourceGrantOut,
    UserAccessOut,
    UserCreate,
    UserPage,
)
from control_plane.schemas.users import UserOut
from control_plane.security import hash_password
from control_plane.user_views import build_user_out, department_names, role_names

router = APIRouter(
    prefix="/admin/users", tags=["admin: users"], dependencies=[Depends(require_admin)]
)


async def _get_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    return user


def _unique(names: list[str]) -> list[str]:
    return sorted({n.strip() for n in names if n.strip()})


async def _resolve_ids(
    session: AsyncSession, model: type[Role] | type[Department], names: list[str], what: str
) -> list[uuid.UUID]:
    rows = (await session.execute(select(model.name, model.id).where(model.name.in_(names)))).all()
    found = {name: ident for name, ident in rows}
    unknown = [n for n in names if n not in found]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown {what}: {', '.join(unknown)}"
        )
    return [found[n] for n in names]


async def _other_active_admins(session: AsyncSession, excluding: uuid.UUID) -> int:
    stmt = (
        select(func.count())
        .select_from(UserRole)
        .join(Role, Role.id == UserRole.role_id)
        .join(User, User.id == UserRole.user_id)
        .where(Role.name == ADMIN_ROLE, User.status == "active", User.id != excluding)
    )
    return int(await session.scalar(stmt) or 0)


@router.get("")
async def list_users(
    session: SessionDep,
    user_status: Literal["pending", "active", "disabled"] | None = Query(
        default=None, alias="status"
    ),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> UserPage:
    where = [] if user_status is None else [User.status == user_status]
    term = (q or "").strip()
    if term:
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        where.append(
            or_(
                User.email.ilike(pattern, escape="\\"),
                User.name.ilike(pattern, escape="\\"),
            )
        )
    total = int(await session.scalar(select(func.count()).select_from(User).where(*where)) or 0)
    rows = await session.scalars(
        select(User).where(*where).order_by(User.created_at, User.id).limit(limit).offset(offset)
    )
    items = [await build_user_out(session, u) for u in rows]
    return UserPage(items=items, total=total, limit=limit, offset=offset)


def access_out(ctx: AccessContext, ranks: dict[str, int]) -> UserAccessOut:
    """Sorted response: principal keys, grants by source type, levels by rank then name."""
    grants = [
        SourceGrantOut(
            source_type=g.source_type,
            levels=sorted(g.levels, key=lambda lv: (ranks.get(lv, len(ranks)), lv)),
        )
        for g in sorted(ctx.grants, key=lambda g: g.source_type)
    ]
    return UserAccessOut(status=ctx.status, principals=ctx.principal_keys(), grants=grants)


@router.get("/{user_id}/access")
async def get_user_access(
    user_id: uuid.UUID, session: SessionDep, admin: AdminUser
) -> UserAccessOut:
    """Preview what this user can read. Admin API: unknown users are a 404, not a deny."""
    user = await _get_user(session, user_id)
    ctx = await build_access_context(session, user.id)
    ranks = {
        str(n): int(r)
        for n, r in (
            await session.execute(select(ClassificationLevel.name, ClassificationLevel.rank))
        ).all()
    }
    await record_audit(
        session,
        actor_id=admin.id,
        action="user.access.view",
        target_type="user",
        target_id=user.id,
    )
    await session.commit()
    return access_out(ctx, ranks)


@router.get("/{user_id}")
async def get_user(user_id: uuid.UUID, session: SessionDep) -> UserOut:
    return await build_user_out(session, await _get_user(session, user_id))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(body: UserCreate, session: SessionDep, admin: AdminUser) -> UserOut:
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid email")
    roles = _unique(body.roles)
    departments = _unique(body.departments)
    role_ids = await _resolve_ids(session, Role, roles, "roles")
    dept_ids = await _resolve_ids(session, Department, departments, "departments")
    if await session.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "a user with this email exists")

    password_hash = await asyncio.to_thread(hash_password, body.password.get_secret_value())
    user = User(
        email=email,
        name=body.name,
        password_hash=password_hash,
        status="active",
        auth_provider="password",
        approved_by=admin.id,
        approved_at=datetime.now(UTC),
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "a user with this email exists") from None
    session.add_all(UserRole(user_id=user.id, role_id=r) for r in role_ids)
    session.add_all(UserDepartment(user_id=user.id, department_id=d) for d in dept_ids)
    await record_audit(
        session,
        actor_id=admin.id,
        action="user.create",
        target_type="user",
        target_id=user.id,
        metadata={"email": email, "roles": roles, "departments": departments},
    )
    await session.commit()
    return await build_user_out(session, user)


@router.post("/{user_id}/approve")
async def approve_user(user_id: uuid.UUID, session: SessionDep, admin: AdminUser) -> UserOut:
    user = await _get_user(session, user_id)
    if user.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"user is {user.status}, not pending")
    user.status = "active"
    user.approved_by = admin.id
    user.approved_at = datetime.now(UTC)
    await record_audit(
        session, actor_id=admin.id, action="user.approve", target_type="user", target_id=user.id
    )
    await session.commit()
    return await build_user_out(session, user)


@router.post("/{user_id}/disable")
async def disable_user(user_id: uuid.UUID, session: SessionDep, admin: AdminUser) -> UserOut:
    if user_id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "you cannot disable yourself")
    user = await _get_user(session, user_id)
    if user.status != "disabled":
        user.status = "disabled"
        await revoke_all_refresh_tokens(session, user.id)
        await record_audit(
            session,
            actor_id=admin.id,
            action="user.disable",
            target_type="user",
            target_id=user.id,
        )
        await session.commit()
    return await build_user_out(session, user)


@router.post("/{user_id}/reject")
async def reject_user(user_id: uuid.UUID, session: SessionDep, admin: AdminUser) -> UserOut:
    user = await _get_user(session, user_id)
    if user.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"user is {user.status}, not pending")
    user.status = "disabled"
    await revoke_all_refresh_tokens(session, user.id)
    await record_audit(
        session, actor_id=admin.id, action="user.reject", target_type="user", target_id=user.id
    )
    await session.commit()
    return await build_user_out(session, user)


@router.post("/{user_id}/enable")
async def enable_user(user_id: uuid.UUID, session: SessionDep, admin: AdminUser) -> UserOut:
    user = await _get_user(session, user_id)
    if user.status != "disabled":
        raise HTTPException(status.HTTP_409_CONFLICT, f"user is {user.status}, not disabled")
    user.status = "active"
    if user.approved_at is None:
        user.approved_by = admin.id
        user.approved_at = datetime.now(UTC)
    await record_audit(
        session, actor_id=admin.id, action="user.enable", target_type="user", target_id=user.id
    )
    await session.commit()
    return await build_user_out(session, user)


@router.put("/{user_id}/password")
async def set_user_password(
    user_id: uuid.UUID, body: PasswordSet, session: SessionDep, admin: AdminUser
) -> UserOut:
    """Reset a password user's password and sign them out everywhere. Never audits the value."""
    user = await _get_user(session, user_id)
    if user.auth_provider != "password":
        raise HTTPException(status.HTTP_409_CONFLICT, "user does not sign in with a password")
    user.password_hash = await asyncio.to_thread(hash_password, body.password.get_secret_value())
    await revoke_all_refresh_tokens(session, user.id)
    await record_audit(
        session,
        actor_id=admin.id,
        action="user.password.set",
        target_type="user",
        target_id=user.id,
    )
    await session.commit()
    return await build_user_out(session, user)


@router.put("/{user_id}/roles")
async def set_user_roles(
    user_id: uuid.UUID, body: RolesSet, session: SessionDep, admin: AdminUser
) -> UserOut:
    user = await _get_user(session, user_id)
    names = _unique(body.roles)
    role_ids = await _resolve_ids(session, Role, names, "roles")
    current = await role_names(session, user.id)
    if (
        ADMIN_ROLE in current
        and ADMIN_ROLE not in names
        and user.status == "active"
        and await _other_active_admins(session, user.id) == 0
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "cannot remove the last admin")
    await session.execute(delete(UserRole).where(UserRole.user_id == user.id))
    session.add_all(UserRole(user_id=user.id, role_id=r) for r in role_ids)
    await record_audit(
        session,
        actor_id=admin.id,
        action="user.roles.set",
        target_type="user",
        target_id=user.id,
        metadata={"old": current, "roles": names},
    )
    await session.commit()
    return await build_user_out(session, user)


@router.put("/{user_id}/departments")
async def set_user_departments(
    user_id: uuid.UUID, body: DepartmentsSet, session: SessionDep, admin: AdminUser
) -> UserOut:
    user = await _get_user(session, user_id)
    names = _unique(body.departments)
    dept_ids = await _resolve_ids(session, Department, names, "departments")
    current = await department_names(session, user.id)
    await session.execute(delete(UserDepartment).where(UserDepartment.user_id == user.id))
    session.add_all(UserDepartment(user_id=user.id, department_id=d) for d in dept_ids)
    await record_audit(
        session,
        actor_id=admin.id,
        action="user.departments.set",
        target_type="user",
        target_id=user.id,
        metadata={"old": current, "departments": names},
    )
    await session.commit()
    return await build_user_out(session, user)
