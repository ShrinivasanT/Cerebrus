"""Admin Secrets routes. The API stores and lists secrets; it can never read a value back."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from sqlalchemy import select

from cb_common.config_keys import SECRET_PREFIX
from cb_common.models import Secret
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, CipherDep, SessionDep, require_admin
from control_plane.schemas.secrets import SECRET_NAME_PATTERN, SecretMeta, SecretPut
from control_plane.secrets_service import delete_secret, put_secret

router = APIRouter(
    prefix="/admin/secrets", tags=["admin: secrets"], dependencies=[Depends(require_admin)]
)

SecretName = Annotated[str, Path(pattern=SECRET_NAME_PATTERN)]


# Phase 7: users' own tokens (``user.<id>.drive_token``). Only that user's connect and
# disconnect write them; admins neither see nor replace them here.
USER_PREFIX = "user."


def _refuse_managed(name: str) -> None:
    """``config.*`` secrets are dashboard settings: their only writer is /admin/settings, which
    also bumps the config revision. ``user.*`` secrets belong to one user's connections."""
    if name.startswith(SECRET_PREFIX):
        raise HTTPException(status.HTTP_409_CONFLICT, "managed by /admin/settings")
    if name.startswith(USER_PREFIX):
        raise HTTPException(status.HTTP_409_CONFLICT, "managed by the user's connections")


@router.get("", response_model=list[SecretMeta])
async def list_secrets(session: SessionDep) -> list[Secret]:
    rows = await session.scalars(
        select(Secret).where(Secret.name.not_like(f"{USER_PREFIX}%")).order_by(Secret.name)
    )
    return list(rows.all())


@router.put("/{name}", response_model=SecretMeta)
async def upsert_secret(
    name: SecretName, body: SecretPut, session: SessionDep, cipher: CipherDep, admin: AdminUser
) -> Secret:
    _refuse_managed(name)
    row, created = await put_secret(session, cipher, name, body.value.get_secret_value(), admin.id)
    await record_audit(
        session,
        actor_id=admin.id,
        action="secret.create" if created else "secret.update",
        target_type="secret",
        target_id=name,
    )
    await session.commit()
    await session.refresh(row)
    return row


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_secret(name: SecretName, session: SessionDep, admin: AdminUser) -> Response:
    _refuse_managed(name)
    if not await delete_secret(session, name):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "secret not found")
    await record_audit(
        session, actor_id=admin.id, action="secret.delete", target_type="secret", target_id=name
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
