from fastapi import APIRouter

from control_plane.deps import CurrentUser, SessionDep
from control_plane.schemas.users import UserOut
from control_plane.user_views import build_user_out

router = APIRouter(tags=["me"])


@router.get("/me")
async def me(user: CurrentUser, session: SessionDep) -> UserOut:
    """The caller's own profile. Works for pending and disabled users too."""
    return await build_user_out(session, user)
