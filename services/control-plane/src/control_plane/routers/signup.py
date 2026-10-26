"""Public email/password signup; creates pending users (track CA)."""

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cb_common.models import User
from control_plane import config_service
from control_plane.audit import record_audit
from control_plane.deps import CipherDep, SessionDep, SettingsDep
from control_plane.ratelimit import limiter
from control_plane.schemas.signup import SignupOut, SignupRequest
from control_plane.security import hash_password

router = APIRouter(prefix="/auth", tags=["signup"])

SIGNUP_LIMIT = "5/hour"


def _domains(value: Any) -> list[str]:
    """Normalize a list (or comma-separated string) setting to lowercase domains."""
    items = value.split(",") if isinstance(value, str) else (value or [])
    return [str(i).strip().lower() for i in items if str(i).strip()]


@router.post("/signup", status_code=status.HTTP_202_ACCEPTED, response_model=SignupOut)
@limiter.limit(SIGNUP_LIMIT)
async def signup(
    request: Request,
    body: SignupRequest,
    session: SessionDep,
    cipher: CipherDep,
    settings: SettingsDep,
) -> Response:
    """Always 202 for an allowed domain, whether or not the email exists (no enumeration)."""
    enabled = await config_service.effective_value(
        session, cipher, settings, "signup.password_enabled"
    )
    if enabled is False:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "signup is disabled")

    email = body.email.strip().lower()
    local, _, domain = email.rpartition("@")
    allowed = _domains(
        await config_service.effective_value(session, cipher, settings, "signup.allowed_domains")
    )
    if not allowed:
        workspace = await config_service.effective_value(
            session, cipher, settings, "oidc.workspace_domain"
        )
        allowed = _domains(workspace or settings.google_workspace_domain)
    if not local or domain not in allowed:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "email domain not allowed")

    # Hash before the lookup so an existing email costs the same as a new one.
    password_hash = await asyncio.to_thread(hash_password, body.password.get_secret_value())
    received = JSONResponse(SignupOut().model_dump(), status_code=status.HTTP_202_ACCEPTED)
    if await session.scalar(select(User.id).where(User.email == email)) is not None:
        return received
    user = User(
        email=email,
        name=body.name,
        password_hash=password_hash,
        status="pending",
        auth_provider="password",
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return received
    await record_audit(
        session, actor_id=user.id, action="auth.signup", target_type="user", target_id=user.id
    )
    await session.commit()
    return received
