"""Admin external identities."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cb_common.models import Identity, User
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, SessionDep, require_admin
from control_plane.schemas.identities import IdentityCreate, IdentityOut

router = APIRouter(
    prefix="/admin/identities", tags=["admin: identities"], dependencies=[Depends(require_admin)]
)


def _out(i: Identity) -> IdentityOut:
    return IdentityOut(
        id=i.id,
        user_id=i.user_id,
        provider=i.provider,
        external_id=i.external_id,
        created_at=i.created_at,
    )


@router.get("")
async def list_identities(
    session: SessionDep, user_id: uuid.UUID | None = None, provider: str | None = None
) -> list[IdentityOut]:
    stmt = select(Identity).order_by(Identity.created_at, Identity.id)
    if user_id is not None:
        stmt = stmt.where(Identity.user_id == user_id)
    if provider is not None:
        stmt = stmt.where(Identity.provider == provider)
    return [_out(i) for i in await session.scalars(stmt)]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_identity(
    body: IdentityCreate, session: SessionDep, admin: AdminUser
) -> IdentityOut:
    if await session.get(User, body.user_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "user not found")
    identity = Identity(user_id=body.user_id, provider=body.provider, external_id=body.external_id)
    session.add(identity)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "identity already exists") from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="identity.create",
        target_type="identity",
        target_id=identity.id,
        metadata={
            "user_id": body.user_id,
            "provider": body.provider,
            "external_id": body.external_id,
        },
    )
    await session.commit()
    return _out(identity)


@router.delete("/{identity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_identity(
    identity_id: uuid.UUID, session: SessionDep, admin: AdminUser
) -> Response:
    identity = await session.get(Identity, identity_id)
    if identity is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "identity not found")
    meta = {
        "user_id": identity.user_id,
        "provider": identity.provider,
        "external_id": identity.external_id,
    }
    await session.delete(identity)
    await record_audit(
        session,
        actor_id=admin.id,
        action="identity.delete",
        target_type="identity",
        target_id=identity_id,
        metadata=meta,
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
