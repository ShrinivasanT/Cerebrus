"""Admin Audit log routes (read-only; reads are not themselves audited)."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from cb_common.models import AuditLog
from control_plane.deps import SessionDep, require_admin
from control_plane.schemas.audit import AuditEntry, AuditPage

router = APIRouter(
    prefix="/admin/audit", tags=["admin: audit"], dependencies=[Depends(require_admin)]
)


@router.get("", response_model=AuditPage)
async def list_audit(
    session: SessionDep,
    actor_user_id: uuid.UUID | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditPage:
    stmt = select(AuditLog)
    if actor_user_id is not None:
        stmt = stmt.where(AuditLog.actor_user_id == actor_user_id)
    if action is not None:
        stmt = stmt.where(AuditLog.action == action)
    if target_type is not None:
        stmt = stmt.where(AuditLog.target_type == target_type)
    if target_id is not None:
        stmt = stmt.where(AuditLog.target_id == target_id)
    if since is not None:
        stmt = stmt.where(AuditLog.created_at >= since)
    if until is not None:
        stmt = stmt.where(AuditLog.created_at <= until)
    stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).offset(offset)
    rows = (await session.scalars(stmt)).all()
    return AuditPage(items=[AuditEntry.model_validate(r) for r in rows], limit=limit, offset=offset)
