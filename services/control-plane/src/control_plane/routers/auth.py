"""Authentication: password login, refresh-token rotation, logout, Google OIDC (a Workspace
domain, or personal accounts when the domain is gmail.com)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from cb_common.logging import get_logger
from cb_common.models import Identity, User
from control_plane import oidc
from control_plane.audit import record_audit
from control_plane.auth_service import (
    authenticate_password,
    issue_token_pair,
    revoke_refresh_token,
    rotate_refresh_token,
    set_refresh_cookie,
)
from control_plane.deps import CipherDep, SessionDep, SettingsDep
from control_plane.oidc import OidcConfig
from control_plane.ratelimit import LOGIN_IP_LIMIT, limiter
from control_plane.schemas.auth import LoginRequest, LogoutRequest, RefreshRequest, TokenPair

router = APIRouter(prefix="/auth", tags=["auth"])
log = get_logger(__name__)


@router.post("/login")
@limiter.limit(LOGIN_IP_LIMIT)
async def login(
    request: Request, body: LoginRequest, session: SessionDep, settings: SettingsDep
) -> TokenPair:
    user = await authenticate_password(session, body.email, body.password)
    pair = await issue_token_pair(session, user.id, settings)
    await record_audit(
        session, actor_id=user.id, action="auth.login", target_type="user", target_id=user.id
    )
    await session.commit()
    return pair


@router.post("/refresh")
async def refresh(body: RefreshRequest, session: SessionDep, settings: SettingsDep) -> TokenPair:
    """Rotate: the presented token is revoked and a new pair issued."""
    result = await rotate_refresh_token(session, body.refresh_token, settings)
    if result.outcome == "reuse":
        # A revoked token being replayed means it may have leaked: the family is revoked.
        await record_audit(
            session,
            actor_id=result.user_id,
            action="auth.refresh_reuse_detected",
            target_type="user",
            target_id=result.user_id,
        )
        await session.commit()
    if result.outcome == "disabled":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")
    if result.outcome != "ok" or result.pair is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid refresh token")
    await session.commit()
    return result.pair


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: LogoutRequest, session: SessionDep) -> Response:
    user_id = await revoke_refresh_token(session, body.refresh_token)
    if user_id is not None:
        await record_audit(
            session,
            actor_id=user_id,
            action="auth.logout",
            target_type="user",
            target_id=user_id,
        )
        await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def google_context(
    request: Request, cipher: CipherDep, settings: SettingsDep
) -> tuple[Any, OidcConfig]:
    """The Google client and effective OIDC values; 503 when not configured.

    Uses its own short session (not the request's), so a not-configured answer needs no
    request-scoped transaction; without a database it falls back to the startup settings.
    """
    factory = getattr(request.app.state, "session_factory", None)
    try:
        if factory is None:
            config = await oidc.load_config(None, cipher, settings)
        else:
            async with factory() as db:
                config = await oidc.load_config(db, cipher, settings)
    except oidc.GoogleNotConfiguredError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "google sign-in is not configured"
        ) from None
    return oidc.get_google_client(settings, config), config


GoogleContext = Annotated[tuple[Any, OidcConfig], Depends(google_context)]


def _dashboard(settings: Any) -> str:
    return str(settings.dashboard_url).rstrip("/")


def _redirect_uri(settings: Any) -> str:
    return f"{_dashboard(settings)}/api/auth/google/callback"


# Consumer Google domains. Their accounts carry no ``hd`` claim, so setting one of these as the
# sign-in domain admits personal accounts instead. Google owns these domains, so a verified
# address on one is a real personal Google account.
PERSONAL_GOOGLE_DOMAINS = frozenset({"gmail.com", "googlemail.com"})


def _domain_allowed(claims: dict[str, Any], email: str, domain: str) -> bool:
    hd = str(claims.get("hd") or "").lower()
    if domain in PERSONAL_GOOGLE_DOMAINS:
        return not hd and email.rpartition("@")[2] in PERSONAL_GOOGLE_DOMAINS
    return hd == domain


def _login_error(settings: Any, code: str) -> RedirectResponse:
    return RedirectResponse(f"{_dashboard(settings)}/login?error={code}", status_code=302)


@router.get("/google/start")
async def google_start(ctx: GoogleContext, request: Request, settings: SettingsDep) -> Any:
    client, config = ctx
    # ``hd`` only narrows Google's account picker to a Workspace domain; personal accounts have
    # none. The callback enforces the domain either way.
    hd = (
        {}
        if config.workspace_domain in PERSONAL_GOOGLE_DOMAINS
        else {"hd": config.workspace_domain}
    )
    return await client.authorize_redirect(request, _redirect_uri(settings), **hd)


@router.get("/google/callback")
async def google_callback(
    ctx: GoogleContext, request: Request, session: SessionDep, settings: SettingsDep
) -> RedirectResponse:
    """Finish Google sign-in: set the session cookie and 302 to the dashboard, or 302 to the
    login page with ``?error=domain|unverified|conflict|disabled|failed``."""
    client, config = ctx
    try:
        token = await client.authorize_access_token(request)
    except Exception as exc:  # Authlib raises several OAuth/state error types
        # ``error`` is the OAuth error code (e.g. invalid_client, mismatching_state): never secret.
        code = getattr(exc, "error", None)
        log.warning(
            "google_callback_failed",
            error_type=type(exc).__name__,
            error_code=code if isinstance(code, str) else None,
        )
        return _login_error(settings, "failed")
    claims: dict[str, Any] = dict(token.get("userinfo") or {})
    sub = claims.get("sub")
    email = str(claims.get("email") or "").strip().lower()
    if not sub or not email:
        return _login_error(settings, "failed")
    if claims.get("email_verified") is not True:
        return _login_error(settings, "unverified")
    if not _domain_allowed(claims, email, config.workspace_domain):
        return _login_error(settings, "domain")

    identity = await session.scalar(
        select(Identity).where(Identity.provider == "google", Identity.external_id == str(sub))
    )
    if identity is not None:
        user = await session.get(User, identity.user_id)
        if user is None:
            return _login_error(settings, "failed")
    else:
        if await session.scalar(select(User.id).where(User.email == email)) is not None:
            # Never auto-link to an existing account by email.
            return _login_error(settings, "conflict")
        user = User(
            email=email,
            name=claims.get("name"),
            status="pending",
            auth_provider="google",
        )
        session.add(user)
        try:
            await session.flush()
            session.add(Identity(user_id=user.id, provider="google", external_id=str(sub)))
            await record_audit(
                session,
                actor_id=user.id,
                action="auth.google_signup",
                target_type="user",
                target_id=user.id,
            )
            await session.flush()
        except IntegrityError:
            await session.rollback()
            return _login_error(settings, "conflict")
    if user.status == "disabled":
        return _login_error(settings, "disabled")

    pair = await issue_token_pair(session, user.id, settings)
    await session.commit()
    target = "/pending" if user.status == "pending" else "/"
    response = RedirectResponse(f"{_dashboard(settings)}{target}", status_code=302)
    set_refresh_cookie(response, pair.refresh_token, settings)
    return response
