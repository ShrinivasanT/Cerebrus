"""The caller's own access summary for the Profile page (Phase 7). Read-only.

Roles and departments, the highest classification level each source type grants them (from the
admin's document policies, via the policy module), and their access to each enabled toolkit
(control.user_toolkit_access: a toolkit without rules is read and write).
"""

from typing import Literal, cast

from fastapi import APIRouter
from sqlalchemy import select, text

from cb_common.models import ClassificationLevel
from cb_policy import build_access_context
from control_plane import portal
from control_plane.deps import ActiveUser, CipherDep, SessionDep, SettingsDep
from control_plane.schemas.me import MyAccessOut, ToolkitAccessOut
from control_plane.user_views import department_names, role_names

router = APIRouter(prefix="/me", tags=["me"])

_TOOLKIT_ACCESS = text("SELECT toolkit, access FROM control.user_toolkit_access(:user_id)")
Access = Literal["none", "read", "write"]


@router.get("/access", response_model=MyAccessOut)
async def my_access(
    user: ActiveUser, session: SessionDep, cipher: CipherDep, settings: SettingsDep
) -> MyAccessOut:
    ctx = await build_access_context(session, user.id)
    ranks = {
        str(n): int(r)
        for n, r in (
            await session.execute(select(ClassificationLevel.name, ClassificationLevel.rank))
        ).all()
    }
    levels = {
        g.source_type: max(g.levels, key=lambda lv: (ranks.get(lv, -1), lv))
        for g in ctx.grants
        if g.levels
    }
    rules = {
        str(r.toolkit): str(r.access)
        for r in (await session.execute(_TOOLKIT_ACCESS, {"user_id": user.id})).all()
    }
    enabled = await portal.enabled_providers(session, cipher, settings)
    toolkits = [
        ToolkitAccessOut(
            toolkit=p.toolkit,
            label=p.label,
            access=cast(Access, rules.get(p.toolkit, "write")),
            level=p.level,
        )
        for p in enabled
        if p.kind == "composio" and p.toolkit
    ]
    return MyAccessOut(
        roles=await role_names(session, user.id),
        departments=await department_names(session, user.id),
        levels=dict(sorted(levels.items())),
        toolkits=toolkits,
    )
