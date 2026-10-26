"""Browser session: refresh token in an httpOnly cookie, CSRF header required (track CA)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.models import User
from control_plane.audit import record_audit
from control_plane.auth_service import (
    REFRESH_COOKIE,
    authenticate_password,
    clear_refresh_cookie,
    issue_token_pair,
    revoke_refresh_token,
    rotate_refresh_token,
    set_refresh_cookie,
)
from control_plane.deps import SessionDep, SettingsDep
from control_plane.ratelimit import LOGIN_IP_LIMIT, limiter
from control_plane.schemas.auth import LoginRequest, TokenPair
from control_plane.schemas.session import SessionOut
from control_plane.settings import ControlPlaneSettings
from control_plane.user_views import build_user_out

CLIENT_HEADER = "X-CB-Client"
CLIENT_VALUE = "dashboard"


async def require_dashboard_client(
    x_cb_client: Annotated[str | None, Header(alias=CLIENT_HEADER)] = None,
) -> None:
    """CSRF guard: a cross-site form post cannot set a custom header."""
    if x_cb_client != CLIENT_VALUE:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing client header")


router = APIRouter(
    prefix="/auth/session", tags=["session"], dependencies=[Depends(require_dashboard_client)]
)


async def _session_response(
    session: AsyncSession, pair: TokenPair, user: User, settings: ControlPlaneSettings
) -> Response:
    """200 SessionOut (no refresh token in the body) plus the refresh cookie."""
    out = SessionOut(
        access_token=pair.access_token,
        expires_in=pair.expires_in,
        user=await build_user_out(session, user),
    )
    response = JSONResponse(out.model_dump(mode="json"))
    set_refresh_cookie(response, pair.refresh_token, settings)
    return response


def _invalid_refresh(settings: ControlPlaneSettings) -> Response:
    response = JSONResponse({"detail": "invalid refresh token"}, status_code=401)
    clear_refresh_cookie(response, settings)
    return response


@router.post("/login", response_model=SessionOut)
@limiter.limit(LOGIN_IP_LIMIT)
async def session_login(
    request: Request, body: LoginRequest, session: SessionDep, settings: SettingsDep
) -> Response:
    user = await authenticate_password(session, body.email, body.password)
    pair = await issue_token_pair(session, user.id, settings)
    await record_audit(
        session,
        actor_id=user.id,
        action="auth.login",
        target_type="user",
        target_id=user.id,
        metadata={"via": "session"},
    )
    await session.commit()
    return await _session_response(session, pair, user, settings)


@router.post("/refresh", response_model=SessionOut)
async def session_refresh(request: Request, session: SessionDep, settings: SettingsDep) -> Response:
    """Rotate the cookie token. Missing/invalid/replayed gives 401 and clears the cookie."""
    plain = request.cookies.get(REFRESH_COOKIE)
    if not plain:
        return _invalid_refresh(settings)
    result = await rotate_refresh_token(session, plain, settings)
    if result.outcome == "reuse":
        # A revoked token being replayed means it may have leaked: the family is revoked.
        await record_audit(
            session,
            actor_id=result.user_id,
            action="auth.refresh_reuse_detected",
            target_type="user",
            target_id=result.user_id,
            metadata={"via": "session"},
        )
        await session.commit()
    if result.outcome == "disabled":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")
    if result.outcome != "ok" or result.pair is None or result.user is None:
        return _invalid_refresh(settings)
    await session.commit()
    return await _session_response(session, result.pair, result.user, settings)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def session_logout(request: Request, session: SessionDep, settings: SettingsDep) -> Response:
    plain = request.cookies.get(REFRESH_COOKIE)
    user_id = await revoke_refresh_token(session, plain) if plain else None
    if user_id is not None:
        await record_audit(
            session,
            actor_id=user_id,
            action="auth.logout",
            target_type="user",
            target_id=user_id,
            metadata={"via": "session"},
        )
        await session.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_refresh_cookie(response, settings)
    return response
