"""Admin departments CRUD."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cb_common.models import Department, ToolPolicy
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, SessionDep, require_admin
from control_plane.schemas.departments import DepartmentCreate, DepartmentOut, DepartmentUpdate

router = APIRouter(
    prefix="/admin/departments",
    tags=["admin: departments"],
    dependencies=[Depends(require_admin)],
)


def _out(dept: Department) -> DepartmentOut:
    return DepartmentOut(id=dept.id, name=dept.name)


async def _get(session: SessionDep, department_id: uuid.UUID) -> Department:
    dept = await session.get(Department, department_id)
    if dept is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    return dept


@router.get("")
async def list_departments(session: SessionDep) -> list[DepartmentOut]:
    rows = await session.scalars(select(Department).order_by(Department.name))
    return [_out(d) for d in rows]


@router.get("/{department_id}")
async def get_department(department_id: uuid.UUID, session: SessionDep) -> DepartmentOut:
    return _out(await _get(session, department_id))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_department(
    body: DepartmentCreate, session: SessionDep, admin: AdminUser
) -> DepartmentOut:
    name = body.name.strip()
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "name must not be blank")
    dept = Department(name=name)
    session.add(dept)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "department already exists") from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="department.create",
        target_type="department",
        target_id=dept.id,
        metadata={"name": name},
    )
    await session.commit()
    return _out(dept)


@router.put("/{department_id}")
async def update_department(
    department_id: uuid.UUID, body: DepartmentUpdate, session: SessionDep, admin: AdminUser
) -> DepartmentOut:
    dept = await _get(session, department_id)
    old = dept.name
    name = body.name.strip()
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "name must not be blank")
    dept.name = name
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "department already exists") from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="department.update",
        target_type="department",
        target_id=dept.id,
        metadata={"old_name": old, "name": name},
    )
    await session.commit()
    return _out(dept)


@router.delete("/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_department(
    department_id: uuid.UUID, session: SessionDep, admin: AdminUser
) -> Response:
    dept = await _get(session, department_id)
    used = await session.scalar(
        select(ToolPolicy.id).where(ToolPolicy.department_id == department_id).limit(1)
    )
    if used is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "in use")
    name = dept.name
    await session.delete(dept)
    await record_audit(
        session,
        actor_id=admin.id,
        action="department.delete",
        target_type="department",
        target_id=department_id,
        metadata={"name": name},
    )
    try:
        await session.commit()
    except IntegrityError:  # still referenced by a policy
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "in use") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
