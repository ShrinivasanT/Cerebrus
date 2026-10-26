"""Admin side of the user portal (Phase 7).

* ``GET /admin/providers``: each provider with its level, whether it is enabled, the org
  connection (org-level) or how many users connected it (Drive), plus the Drive redirect URI to
  register for personal Drive connections. Enabling is the ``providers.enabled`` setting.
* ``POST/DELETE /admin/org-connections/{provider}``: the shared account behind an org-level
  provider (Composio entity ``org``). Tool policies decide who may use it.
* ``GET /admin/user-connections?ids=``: channels linked and providers connected per user, for
  the Users page.
"""

import asyncio
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select

from cb_common import providers
from cb_common.models import Identity, UserDriveConnection
from control_plane import portal
from control_plane.agent_client import (
    ORG_ENTITY,
    AgentTools,
    AgentToolsDep,
    AgentUnavailableError,
    ToolkitNotEnabledError,
)
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, CipherDep, SessionDep, SettingsDep, require_admin

router = APIRouter(
    prefix="/admin", tags=["admin: providers"], dependencies=[Depends(require_admin)]
)

MAX_IDS = 100
ConnState = Literal["connected", "not_connected", "unavailable"]


class ProviderAdminOut(BaseModel):
    id: str
    label: str
    description: str
    level: Literal["user", "org"]
    kind: Literal["drive", "composio"]
    enabled: bool
    # Org-level only: the shared account's state.
    org_status: ConnState | None = None
    # Drive only: users with a working connection.
    connected_users: int | None = None


class ProvidersAdminOut(BaseModel):
    providers: list[ProviderAdminOut]
    drive_mode: str
    user_drive_enabled: bool
    drive_redirect_uri: str


class OrgConnectOut(BaseModel):
    provider: str
    redirect_url: str | None
    status: Literal["connected", "redirect"]


class UserConnectionsOut(BaseModel):
    user_id: uuid.UUID
    channels: list[str]
    # Connected user-level providers; None when the agent could not be asked.
    providers: list[str] | None


async def _org_states(agent: AgentTools, toolkits: list[str]) -> dict[str, ConnState]:
    if not toolkits:
        return {}
    try:
        found = await agent.connections(ORG_ENTITY, toolkits)
    except (AgentUnavailableError, ToolkitNotEnabledError):
        return dict.fromkeys(toolkits, "unavailable")
    return {
        tk: ("unavailable" if tk not in found else "connected" if found[tk] else "not_connected")
        for tk in toolkits
    }


@router.get("/providers", response_model=ProvidersAdminOut)
async def list_providers(
    session: SessionDep, cipher: CipherDep, settings: SettingsDep, agent: AgentToolsDep
) -> ProvidersAdminOut:
    enabled = {p.id for p in await portal.enabled_providers(session, cipher, settings)}
    org = await _org_states(
        agent, [p.toolkit for p in providers.org_level() if p.toolkit and p.id in enabled]
    )
    drive_users = await session.scalar(
        select(func.count())
        .select_from(UserDriveConnection)
        .where(UserDriveConnection.status == "connected")
    )
    return ProvidersAdminOut(
        providers=[
            ProviderAdminOut(
                id=p.id,
                label=p.label,
                description=p.description,
                level=p.level,
                kind=p.kind,
                enabled=p.id in enabled,
                org_status=(
                    org.get(p.toolkit or "", "not_connected") if p.level == "org" else None
                ),
                connected_users=int(drive_users or 0) if p.kind == "drive" else None,
            )
            for p in providers.PROVIDERS
        ],
        drive_mode=await portal.drive_mode(session, cipher, settings),
        user_drive_enabled=await portal.user_drive_enabled(session, cipher, settings),
        drive_redirect_uri=settings.drive_redirect_uri,
    )


def _org_provider(provider_id: str) -> providers.Provider:
    spec = providers.get(provider_id)
    if spec is None or spec.level != "org" or spec.toolkit is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not an org-level provider")
    return spec


@router.post("/org-connections/{provider}", response_model=OrgConnectOut)
async def connect_org(
    provider: str,
    admin: AdminUser,
    session: SessionDep,
    settings: SettingsDep,
    agent: AgentToolsDep,
) -> OrgConnectOut:
    spec = _org_provider(provider)
    assert spec.toolkit is not None
    callback = f"{settings.dashboard_url.rstrip('/')}/connectors?connected={spec.id}"
    try:
        url = await agent.connect(ORG_ENTITY, spec.toolkit, callback)
    except ToolkitNotEnabledError:
        raise HTTPException(status.HTTP_409_CONFLICT, "this toolkit is turned off") from None
    except AgentUnavailableError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "connections are temporarily unavailable"
        ) from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="org_connection.connect",
        target_type="provider",
        target_id=spec.id,
        metadata={"redirect": url is not None},
    )
    await session.commit()
    return OrgConnectOut(
        provider=spec.id, redirect_url=url, status="redirect" if url else "connected"
    )


@router.delete("/org-connections/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_org(
    provider: str, admin: AdminUser, session: SessionDep, agent: AgentToolsDep
) -> Response:
    spec = _org_provider(provider)
    assert spec.toolkit is not None
    try:
        removed = await agent.disconnect(ORG_ENTITY, spec.toolkit)
    except ToolkitNotEnabledError:
        removed = False
    except AgentUnavailableError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "connections are temporarily unavailable"
        ) from None
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not connected")
    await record_audit(
        session,
        actor_id=admin.id,
        action="org_connection.disconnect",
        target_type="provider",
        target_id=spec.id,
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/user-connections", response_model=list[UserConnectionsOut])
async def user_connections(
    session: SessionDep,
    cipher: CipherDep,
    settings: SettingsDep,
    agent: AgentToolsDep,
    ids: Annotated[str, Query(max_length=MAX_IDS * 37)],
) -> list[UserConnectionsOut]:
    try:
        user_ids = list(dict.fromkeys(uuid.UUID(v) for v in ids.split(",") if v.strip()))
    except ValueError:
        raise HTTPException(422, "ids must be comma-separated user ids") from None
    if len(user_ids) > MAX_IDS:
        raise HTTPException(422, f"at most {MAX_IDS} ids")
    if not user_ids:
        return []
    linked: dict[uuid.UUID, list[str]] = {}
    for row in await session.execute(
        select(Identity.user_id, Identity.provider).where(Identity.user_id.in_(user_ids))
    ):
        linked.setdefault(row.user_id, []).append(row.provider)
    drive = set(
        await session.scalars(
            select(UserDriveConnection.user_id).where(
                UserDriveConnection.user_id.in_(user_ids),
                UserDriveConnection.status == "connected",
            )
        )
    )
    enabled = await portal.enabled_providers(session, cipher, settings)
    composio = [p for p in enabled if p.level == "user" and p.kind == "composio" and p.toolkit]
    toolkits = [p.toolkit for p in composio if p.toolkit]

    async def ask(uid: uuid.UUID) -> dict[str, bool] | None:
        try:
            return await agent.connections(uid, toolkits)
        except (AgentUnavailableError, ToolkitNotEnabledError):
            return None

    answers = await asyncio.gather(*(ask(uid) for uid in user_ids)) if toolkits else []
    by_user = dict(zip(user_ids, answers, strict=False))
    out: list[UserConnectionsOut] = []
    for uid in user_ids:
        found = by_user.get(uid, {}) if toolkits else {}
        names: list[str] | None
        if found is None:
            names = None
        else:
            names = [p.id for p in composio if found.get(p.toolkit or "")]
            if uid in drive and any(p.kind == "drive" for p in enabled):
                names.insert(0, providers.GOOGLE_DRIVE)
        out.append(
            UserConnectionsOut(user_id=uid, channels=sorted(linked.get(uid, [])), providers=names)
        )
    return out
