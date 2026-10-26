"""Helpers to read a user's roles/departments and build ``UserOut``."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.models import Department, Role, User, UserDepartment, UserRole
from control_plane.schemas.users import UserOut


async def role_names(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    stmt = (
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user_id)
        .order_by(Role.name)
    )
    return list((await session.scalars(stmt)).all())


async def department_names(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    stmt = (
        select(Department.name)
        .join(UserDepartment, UserDepartment.department_id == Department.id)
        .where(UserDepartment.user_id == user_id)
        .order_by(Department.name)
    )
    return list((await session.scalars(stmt)).all())


async def build_user_out(session: AsyncSession, user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        status=user.status,
        auth_provider=user.auth_provider,
        roles=await role_names(session, user.id),
        departments=await department_names(session, user.id),
        created_at=user.created_at,
        approved_by=user.approved_by,
        approved_at=user.approved_at,
        onboarded_at=user.onboarded_at,
    )
