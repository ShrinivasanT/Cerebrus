"""Admin dashboard settings: GET/PUT/DELETE /admin/settings[/{key}] (track CB).

Secret settings live in the vault and are never returned: the views carry ``is_set`` and a
last-4 hint only. Every write bumps the config revision in the same transaction.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from cb_common import config_keys
from control_plane import config_service
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, CipherDep, SessionDep, SettingsDep, require_admin
from control_plane.schemas.settings import SettingPut, SettingsOut, SettingView

router = APIRouter(
    prefix="/admin/settings", tags=["admin: settings"], dependencies=[Depends(require_admin)]
)


def _spec(key: str) -> config_keys.ConfigKey:
    spec = config_keys.BY_KEY.get(key)
    if spec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown setting")
    return spec


@router.get("")
async def list_settings(
    session: SessionDep,
    cipher: CipherDep,
    settings: SettingsDep,
    group: Annotated[str | None, Query(max_length=32)] = None,
) -> SettingsOut:
    if group is not None and group not in config_keys.GROUPS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown group")
    return await config_service.settings_view(session, cipher, settings, group)


@router.put("/{key}")
async def put_setting(
    key: str, body: SettingPut, session: SessionDep, cipher: CipherDep, admin: AdminUser
) -> SettingView:
    spec = _spec(key)
    try:
        view = await config_service.put_setting(session, cipher, key, body.value, admin.id)
    except config_keys.ConfigValueError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    # The value is never audited, only which setting changed and where it is stored.
    await record_audit(
        session,
        actor_id=admin.id,
        action="setting.update",
        target_type="setting",
        target_id=key,
        metadata={"setting": key, "stored_in": "vault" if spec.secret else "table"},
    )
    await session.commit()
    return view


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_setting(key: str, session: SessionDep, admin: AdminUser) -> Response:
    spec = _spec(key)
    if not await config_service.delete_setting(session, key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "setting is not stored")
    await record_audit(
        session,
        actor_id=admin.id,
        action="setting.delete",
        target_type="setting",
        target_id=key,
        metadata={"setting": key, "stored_in": "vault" if spec.secret else "table"},
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
