"""Admin classification levels: list, create and delete custom levels."""

import contextlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cb_common.models import ClassificationLevel, Policy, Source
from cb_connectors import InvalidConnectorConfigError, UnknownConnectorError, registry
from control_plane.audit import record_audit
from control_plane.deps import AdminUser, SessionDep, require_admin
from control_plane.schemas.levels import BUILT_IN_LEVELS, LEVEL_NAME_PATTERN, LevelCreate, LevelOut
from control_plane.schemas.sources import config_levels

router = APIRouter(
    prefix="/admin/levels", tags=["admin: levels"], dependencies=[Depends(require_admin)]
)

LevelName = Annotated[str, Path(pattern=LEVEL_NAME_PATTERN)]


@router.get("")
async def list_levels(session: SessionDep) -> list[LevelOut]:
    rows = await session.scalars(select(ClassificationLevel).order_by(ClassificationLevel.rank))
    return [LevelOut(name=r.name, rank=r.rank) for r in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_level(body: LevelCreate, session: SessionDep, admin: AdminUser) -> LevelOut:
    session.add(ClassificationLevel(name=body.name, rank=body.rank))
    try:
        await session.flush()
    except IntegrityError:  # the name or the rank is taken
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "level name or rank already exists") from None
    await record_audit(
        session,
        actor_id=admin.id,
        action="level.create",
        target_type="level",
        target_id=body.name,
        metadata={"name": body.name, "rank": body.rank},
    )
    await session.commit()
    return LevelOut(name=body.name, rank=body.rank)


async def _used_by_source(session: SessionDep, name: str) -> bool:
    """True if any source config names the level (``default_level`` or a folder rule)."""
    for source in await session.scalars(select(Source)):
        wanted = config_levels(source.config)
        with contextlib.suppress(UnknownConnectorError, InvalidConnectorConfigError):
            # Include connector defaults (e.g. default_level) the stored config may omit.
            wanted |= config_levels(
                registry.validate_config(source.type, source.config).model_dump()
            )
        if name in wanted:
            return True
    return False


@router.delete("/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_level(name: LevelName, session: SessionDep, admin: AdminUser) -> Response:
    level = await session.get(ClassificationLevel, name)
    if level is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "level not found")
    if name in BUILT_IN_LEVELS:
        raise HTTPException(status.HTTP_409_CONFLICT, "built-in")
    in_policy = await session.scalar(select(Policy.id).where(Policy.max_level == name).limit(1))
    if in_policy is not None or await _used_by_source(session, name):
        raise HTTPException(status.HTTP_409_CONFLICT, "in use")
    rank = level.rank
    await session.delete(level)
    await record_audit(
        session,
        actor_id=admin.id,
        action="level.delete",
        target_type="level",
        target_id=name,
        metadata={"name": name, "rank": rank},
    )
    try:
        await session.commit()
    except IntegrityError:  # a policy was created meanwhile
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "in use") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)
