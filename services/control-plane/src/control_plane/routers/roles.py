"""Admin roles CRUD."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cb_common.models import Role, ToolPolicy
from control_plane.audit import record_audit
from control_plane.deps import ADMIN_ROLE, AdminUser, SessionDep, require_admin
from control_plane.schemas.roles import RoleCreate, RoleOut, RoleUpdate

router = APIRouter(
    prefix="/admin/roles", tags=["admin: roles"], dependencies=[Depends(require_admin)]
)


def _out(role: Role) -> RoleOut:
    return RoleOut(id=role.id, name=role.name, description=role.description)


async def _get(session: SessionDep, role_id: uuid.UUID) -> Role:
    role = await session.get(Role, role_id)
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "role not found")
    return role


def _clean_name(raw: str) -> str:
    name = raw.strip()
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "name must not be blank")
    return name


@router.get("")
async def list_roles(session: SessionDep) -> list[RoleOut]:
    return [_out(r) for r in await session.scalars(select(Role).order_by(Role.name))]


@router.get("/{role_id}")
async def get_role(role_id: uuid.UUID, session: SessionDep) -> RoleOut:
    return _out(await _get(session, role_id))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_role(body: RoleCreate, session: SessionDep, admin: AdminUser) -> RoleOut:
    role = Role(name=_clean_name(body.name), description=body.description)
    session.add(role)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "role already exists") from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="role.create",
        target_type="role",
        target_id=role.id,
        metadata={"name": role.name},
    )
    await session.commit()
    return _out(role)


@router.put("/{role_id}")
async def update_role(
    role_id: uuid.UUID, body: RoleUpdate, session: SessionDep, admin: AdminUser
) -> RoleOut:
    role = await _get(session, role_id)
    old = role.name
    changes = body.model_fields_set
    if "name" in changes and body.name is not None:
        new_name = _clean_name(body.name)
        if old == ADMIN_ROLE and new_name != ADMIN_ROLE:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "the admin role cannot be renamed")
        role.name = new_name
    if "description" in changes:
        role.description = body.description
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "role already exists") from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="role.update",
        target_type="role",
        target_id=role.id,
        metadata={"old_name": old, "name": role.name, "description": role.description},
    )
    await session.commit()
    return _out(role)


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(role_id: uuid.UUID, session: SessionDep, admin: AdminUser) -> Response:
    role = await _get(session, role_id)
    if role.name == ADMIN_ROLE:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "the admin role cannot be deleted")
    used = await session.scalar(select(ToolPolicy.id).where(ToolPolicy.role_id == role_id).limit(1))
    if used is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "in use")
    name = role.name
    await session.delete(role)
    await record_audit(
        session,
        actor_id=admin.id,
        action="role.delete",
        target_type="role",
        target_id=role_id,
        metadata={"name": name},
    )
    try:
        await session.commit()
    except IntegrityError:  # still referenced by a policy
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "in use") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
