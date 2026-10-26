"""The caller's own traces (Phase 7): the admin trace queries with ``user_id`` forced to the
caller. Another user's trace is a 404 (indistinguishable from a missing one), never a 403."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query

from control_plane.deps import ActiveUser, SessionDep
from control_plane.obs import OptionalObsSessionDep
from control_plane.routers.traces import load_trace, trace_page
from control_plane.schemas.traces import TraceOut, TracePage

router = APIRouter(prefix="/me/traces", tags=["me"])


@router.get("", response_model=TracePage)
async def my_traces(
    user: ActiveUser,
    session: SessionDep,
    since: datetime | None = None,
    until: datetime | None = None,
    root: Literal["agent.message", "agent.callback"] | None = None,
    status_filter: Annotated[Literal["ok", "error"] | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TracePage:
    return await trace_page(
        session,
        since=since,
        until=until,
        root=root,
        user_id=user.id,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )


@router.get("/{trace_id}", response_model=TraceOut)
async def my_trace(
    user: ActiveUser,
    session: SessionDep,
    obs: OptionalObsSessionDep,
    trace_id: Annotated[str, Path(min_length=1, max_length=128)],
) -> TraceOut:
    return await load_trace(session, obs, trace_id, owner=user.id)
