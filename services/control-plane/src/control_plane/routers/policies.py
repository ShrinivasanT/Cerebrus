"""Admin Policies CRUD. Policies are stored only, not enforced yet.

TODO(phase-3): enforce policies in retrieval/ingestion (cb_policy).
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.models import ClassificationLevel, Department, Policy, Role
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, SessionDep, require_admin
from control_plane.schemas.policies import PolicyCreate, PolicyOut, PolicyPatch

router = APIRouter(
    prefix="/admin/policies", tags=["admin: policies"], dependencies=[Depends(require_admin)]
)


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)


async def _validate_refs(
    session: AsyncSession,
    *,
    role_id: uuid.UUID | None,
    department_id: uuid.UUID | None,
    max_level: str,
) -> None:
    if role_id is not None and await session.get(Role, role_id) is None:
        raise _invalid("role_id does not exist")
    if department_id is not None and await session.get(Department, department_id) is None:
        raise _invalid("department_id does not exist")
    if await session.get(ClassificationLevel, max_level) is None:
        raise _invalid("max_level is not a known classification level")


async def _get_or_404(session: AsyncSession, policy_id: uuid.UUID) -> Policy:
    policy = await session.get(Policy, policy_id)
    if policy is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "policy not found")
    return policy


def _snapshot(p: Policy) -> dict[str, object]:
    return {
        "source_type": p.source_type,
        "role_id": p.role_id,
        "department_id": p.department_id,
        "max_level": p.max_level,
        "effect": p.effect,
    }


@router.get("", response_model=list[PolicyOut])
async def list_policies(session: SessionDep) -> list[Policy]:
    stmt = select(Policy).order_by(Policy.created_at, Policy.id)
    return list((await session.scalars(stmt)).all())


@router.get("/{policy_id}", response_model=PolicyOut)
async def get_policy(policy_id: uuid.UUID, session: SessionDep) -> Policy:
    return await _get_or_404(session, policy_id)


@router.post("", response_model=PolicyOut, status_code=status.HTTP_201_CREATED)
async def create_policy(body: PolicyCreate, session: SessionDep, admin: AdminUser) -> Policy:
    await _validate_refs(
        session, role_id=body.role_id, department_id=body.department_id, max_level=body.max_level
    )
    policy = Policy(**body.model_dump(), created_by=admin.id)
    session.add(policy)
    await session.flush()
    await record_audit(
        session,
        actor_id=admin.id,
        action="policy.create",
        target_type="policy",
        target_id=policy.id,
        metadata=_snapshot(policy),
    )
    await session.commit()
    await session.refresh(policy)
    return policy


async def _apply(
    session: AsyncSession, policy: Policy, changes: dict[str, object], admin: AdminUser
) -> Policy:
    before = _snapshot(policy)
    merged = {**before, **changes}
    # Validate before mutating the ORM object: autoflush would otherwise hit the FK first.
    await _validate_refs(
        session,
        role_id=merged["role_id"],  # type: ignore[arg-type]
        department_id=merged["department_id"],  # type: ignore[arg-type]
        max_level=str(merged["max_level"]),
    )
    for field, value in changes.items():
        setattr(policy, field, value)
    policy.updated_at = datetime.now(UTC)
    await record_audit(
        session,
        actor_id=admin.id,
        action="policy.update",
        target_type="policy",
        target_id=policy.id,
        metadata={"before": before, "after": _snapshot(policy)},
    )
    await session.commit()
    await session.refresh(policy)
    return policy


@router.put("/{policy_id}", response_model=PolicyOut)
async def replace_policy(
    policy_id: uuid.UUID, body: PolicyCreate, session: SessionDep, admin: AdminUser
) -> Policy:
    policy = await _get_or_404(session, policy_id)
    return await _apply(session, policy, body.model_dump(), admin)


@router.patch("/{policy_id}", response_model=PolicyOut)
async def patch_policy(
    policy_id: uuid.UUID, body: PolicyPatch, session: SessionDep, admin: AdminUser
) -> Policy:
    policy = await _get_or_404(session, policy_id)
    changes = body.model_dump(exclude_unset=True)
    for required in ("source_type", "max_level", "effect"):
        if required in changes and changes[required] is None:
            raise _invalid(f"{required} must not be null")
    return await _apply(session, policy, changes, admin)


@router.delete("/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_policy(policy_id: uuid.UUID, session: SessionDep, admin: AdminUser) -> Response:
    policy = await _get_or_404(session, policy_id)
    snapshot = _snapshot(policy)
    await session.delete(policy)
    await record_audit(
        session,
        actor_id=admin.id,
        action="policy.delete",
        target_type="policy",
        target_id=policy_id,
        metadata=snapshot,
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
