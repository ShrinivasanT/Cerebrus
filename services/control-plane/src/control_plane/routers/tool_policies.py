"""Admin tool policies: who may use which Composio toolkit (track CB).

A toolkit with no rules stays open to every linked, active user; once it has a rule only users
matching a rule get it ('write' implies read). The agent reads the result through
control.user_toolkit_access().
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cb_common import config_keys
from cb_common.models import Department, Role, ToolPolicy
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, SessionDep, require_admin
from control_plane.schemas.tool_policies import ToolPolicyCreate, ToolPolicyOut

router = APIRouter(
    prefix="/admin/tool-policies",
    tags=["admin: tool policies"],
    dependencies=[Depends(require_admin)],
)


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)


def _snapshot(p: ToolPolicy) -> dict[str, object]:
    return {
        "toolkit": p.toolkit,
        "role_id": p.role_id,
        "department_id": p.department_id,
        "access": p.access,
    }


@router.get("", response_model=list[ToolPolicyOut])
async def list_tool_policies(session: SessionDep) -> list[ToolPolicy]:
    stmt = select(ToolPolicy).order_by(ToolPolicy.toolkit, ToolPolicy.created_at, ToolPolicy.id)
    return list((await session.scalars(stmt)).all())


@router.post("", response_model=ToolPolicyOut, status_code=status.HTTP_201_CREATED)
async def create_tool_policy(
    body: ToolPolicyCreate, session: SessionDep, admin: AdminUser
) -> ToolPolicy:
    if body.toolkit not in config_keys.get("composio.toolkits").choices:
        raise _invalid("unknown toolkit")
    if body.role_id is not None and await session.get(Role, body.role_id) is None:
        raise _invalid("role_id does not exist")
    if body.department_id is not None and await session.get(Department, body.department_id) is None:
        raise _invalid("department_id does not exist")
    policy = ToolPolicy(**body.model_dump(), created_by=admin.id)
    session.add(policy)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "tool policy already exists") from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="tool_policy.create",
        target_type="tool_policy",
        target_id=policy.id,
        metadata=_snapshot(policy),
    )
    await session.commit()
    await session.refresh(policy)
    return policy


@router.delete("/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tool_policy(
    policy_id: uuid.UUID, session: SessionDep, admin: AdminUser
) -> Response:
    policy = await session.get(ToolPolicy, policy_id)
    if policy is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tool policy not found")
    snapshot = _snapshot(policy)
    await session.delete(policy)
    await record_audit(
        session,
        actor_id=admin.id,
        action="tool_policy.delete",
        target_type="tool_policy",
        target_id=policy_id,
        metadata=snapshot,
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
