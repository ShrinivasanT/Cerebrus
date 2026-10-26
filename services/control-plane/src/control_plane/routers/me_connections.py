"""The caller's own chat channels and provider connections (Phase 7).

* ``GET /me/channels``: every channel in ``cb_common.channels`` with ``available`` and ``linked``.
* ``GET /me/connections``: every enabled user-level provider. Google Drive comes from
  control.user_drive_connections; Gmail and Calendar from the agent (Composio, entity = me).
* ``POST /me/connections/{provider}/connect`` / ``DELETE /me/connections/{provider}``.

Google Drive is a Google OAuth web flow (``drive.readonly``, offline, consent) bound to the
browser through the OAuth state cookie, which also carries the caller's id: the callback is a
top-level redirect without a bearer token. The refresh token goes to the vault as
``user.<id>.drive_token`` and is never returned or logged. In fake Drive mode connecting is
instant and the worker serves the user a slice of the demo corpus.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common import channels, providers
from cb_common.jobs import JobType
from cb_common.logging import get_logger
from cb_common.models import Identity, User, UserDriveConnection
from control_plane import portal
from control_plane.agent_client import AgentToolsDep, AgentUnavailableError, ToolkitNotEnabledError
from control_plane.audit import record_audit
from control_plane.deps import ActiveUser, CipherDep, SessionDep, SettingsDep
from control_plane.jobs import PublisherDep
from control_plane.schemas.me import ChannelOut, ConnectionOut, ConnectStart
from control_plane.secrets_service import delete_secret, get_secret_value, put_secret
from control_plane.security import SecretsCipher
from control_plane.settings import ControlPlaneSettings

router = APIRouter(prefix="/me", tags=["me"])
log = get_logger(__name__)

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
_SESSION_USER = "drive_connect_user"
_SESSION_RETURN = "drive_connect_return"
# Where the callback may send the browser back to (never a caller-supplied URL).
RETURN_PATHS = {"connections": "/connections", "welcome": "/welcome"}


# --- channels -------------------------------------------------------------------------------


@router.get("/channels", response_model=list[ChannelOut])
async def my_channels(
    user: ActiveUser, session: SessionDep, settings: SettingsDep
) -> list[ChannelOut]:
    linked = {
        row.provider: row.created_at
        for row in await session.scalars(select(Identity).where(Identity.user_id == user.id))
    }
    bot = await portal.telegram_bot_username(settings)
    return [
        ChannelOut(
            id=c.id,
            label=c.label,
            available=c.available,
            linked=c.id in linked,
            linked_at=linked.get(c.id),
            bot_username=bot if c.id == channels.TELEGRAM else None,
        )
        for c in channels.CHANNELS
    ]


# --- providers ------------------------------------------------------------------------------


async def _user_provider(
    provider_id: str, session: AsyncSession, cipher: SecretsCipher, settings: ControlPlaneSettings
) -> providers.Provider:
    """An enabled, user-level provider, else 404 (org-level ones are the admin's)."""
    provider = providers.get(provider_id)
    enabled = await portal.enabled_providers(session, cipher, settings)
    if provider is None or provider.level != "user" or provider not in enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "provider not available")
    return provider


def _drive_out(provider: providers.Provider, row: UserDriveConnection | None) -> ConnectionOut:
    if row is None or row.status == "revoked":
        state = "not_connected"
    else:
        state = "connected" if row.status == "connected" else "error"
    return ConnectionOut(
        provider=provider.id,
        label=provider.label,
        description=provider.description,
        level=provider.level,
        status=state,
        account=row.google_email if row is not None and state != "not_connected" else None,
        error=row.last_error if row is not None and state == "error" else None,
    )


@router.get("/connections", response_model=list[ConnectionOut])
async def my_connections(
    user: ActiveUser,
    session: SessionDep,
    cipher: CipherDep,
    settings: SettingsDep,
    agent: AgentToolsDep,
) -> list[ConnectionOut]:
    enabled = await portal.enabled_providers(session, cipher, settings)
    user_level = [p for p in enabled if p.level == "user"]
    toolkits = [p.toolkit for p in user_level if p.kind == "composio" and p.toolkit]
    composio: dict[str, bool] | None
    try:
        composio = await agent.connections(user.id, toolkits) if toolkits else {}
    except (AgentUnavailableError, ToolkitNotEnabledError):
        composio = None
    drive = await session.get(UserDriveConnection, user.id)
    out: list[ConnectionOut] = []
    for p in user_level:
        if p.kind == "drive":
            out.append(_drive_out(p, drive))
            continue
        if composio is None or p.toolkit not in composio:
            state = "unavailable"
        else:
            state = "connected" if composio[p.toolkit] else "not_connected"
        out.append(
            ConnectionOut(
                provider=p.id,
                label=p.label,
                description=p.description,
                level=p.level,
                status=state,
            )
        )
    return out


def _callback_url(settings: ControlPlaneSettings, provider_id: str, return_to: str) -> str:
    path = RETURN_PATHS[return_to]
    return f"{settings.dashboard_url.rstrip('/')}{path}?connected={provider_id}"


@router.post("/connections/{provider}/connect", response_model=ConnectStart)
async def connect_provider(
    provider: str,
    request: Request,
    user: ActiveUser,
    session: SessionDep,
    cipher: CipherDep,
    settings: SettingsDep,
    agent: AgentToolsDep,
    publisher: PublisherDep,
    return_to: Annotated[str, Query(pattern="^(connections|welcome)$")] = "connections",
) -> ConnectStart:
    spec = await _user_provider(provider, session, cipher, settings)
    if spec.kind == "drive":
        return await _connect_drive(request, user, session, cipher, settings, publisher, return_to)
    assert spec.toolkit is not None
    try:
        url = await agent.connect(
            user.id, spec.toolkit, _callback_url(settings, spec.id, return_to)
        )
    except ToolkitNotEnabledError:
        raise HTTPException(status.HTTP_409_CONFLICT, "this provider is turned off") from None
    except AgentUnavailableError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "connections are temporarily unavailable"
        ) from None
    await record_audit(
        session,
        actor_id=user.id,
        action="connection.connect",
        target_type="user",
        target_id=user.id,
        metadata={"provider": spec.id, "redirect": url is not None},
    )
    await session.commit()
    return ConnectStart(
        provider=spec.id, redirect_url=url, status="redirect" if url else "connected"
    )


@router.delete("/connections/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_provider(
    provider: str,
    user: ActiveUser,
    session: SessionDep,
    cipher: CipherDep,
    settings: SettingsDep,
    agent: AgentToolsDep,
    publisher: PublisherDep,
) -> Response:
    spec = providers.get(provider)
    if spec is None or spec.level != "user":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "provider not available")
    if spec.kind == "drive":
        removed = await _disconnect_drive(user.id, session, cipher)
    else:
        assert spec.toolkit is not None
        try:
            removed = await agent.disconnect(user.id, spec.toolkit)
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
        actor_id=user.id,
        action="connection.disconnect",
        target_type="user",
        target_id=user.id,
        metadata={"provider": spec.id},
    )
    await session.commit()
    if spec.kind == "drive":
        await _publish_drive(publisher, JobType.USER_DRIVE_DISCONNECT, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Google Drive (user-level) --------------------------------------------------------------


def _drive_oauth(request: Request, settings: ControlPlaneSettings) -> Any:
    """The authlib client for the Drive web flow (the sign-in OIDC client, wider scope)."""
    oauth: OAuth | None = getattr(request.app.state, "drive_oauth", None)
    if oauth is None:
        if not settings.google_configured or settings.oidc_client_secret is None:
            return None
        oauth = OAuth()
        oauth.register(
            name="google_drive",
            server_metadata_url=(
                f"{settings.oidc_issuer.rstrip('/')}/.well-known/openid-configuration"
            ),
            client_id=settings.oidc_client_id,
            client_secret=settings.oidc_client_secret.get_secret_value(),
            client_kwargs={"scope": f"openid email {DRIVE_SCOPE}"},
        )
        request.app.state.drive_oauth = oauth
    return oauth.create_client("google_drive")


async def _store_drive(
    session: AsyncSession,
    cipher: SecretsCipher,
    user_id: uuid.UUID,
    token: dict[str, Any],
    google_email: str | None,
) -> None:
    await put_secret(
        session, cipher, portal.drive_secret_name(user_id), json.dumps(token), actor_id=user_id
    )
    now = datetime.now(UTC)
    stmt = pg_insert(UserDriveConnection).values(
        user_id=user_id,
        google_email=google_email,
        status="connected",
        last_error=None,
        connected_at=now,
        updated_at=now,
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[UserDriveConnection.user_id],
            set_={
                "google_email": stmt.excluded.google_email,
                "status": "connected",
                "last_error": None,
                "connected_at": now,
                "updated_at": now,
            },
        )
    )


async def _connect_drive(
    request: Request,
    user: User,
    session: AsyncSession,
    cipher: SecretsCipher,
    settings: ControlPlaneSettings,
    publisher: PublisherDep,
    return_to: str,
) -> ConnectStart:
    if not await portal.user_drive_enabled(session, cipher, settings):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "your admin has not turned on personal Drive connections"
        )
    if await portal.drive_mode(session, cipher, settings) == "fake":
        # Demo mode: the worker gives this persona its slice of the demo corpus.
        await _store_drive(session, cipher, user.id, {"mode": "fake"}, user.email)
        await record_audit(
            session,
            actor_id=user.id,
            action="connection.connect",
            target_type="user",
            target_id=user.id,
            metadata={"provider": providers.GOOGLE_DRIVE, "mode": "fake"},
        )
        await session.commit()
        await _publish_drive(publisher, JobType.USER_DRIVE_BACKFILL, user.id)
        return ConnectStart(provider=providers.GOOGLE_DRIVE, redirect_url=None, status="connected")
    client = _drive_oauth(request, settings)
    if client is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Google sign-in is not configured")
    redirect = await client.authorize_redirect(
        request,
        settings.drive_redirect_uri,
        access_type="offline",
        prompt="consent",
        include_granted_scopes="true",
        login_hint=user.email,
    )
    request.session[_SESSION_USER] = str(user.id)
    request.session[_SESSION_RETURN] = return_to
    return ConnectStart(
        provider=providers.GOOGLE_DRIVE,
        redirect_url=redirect.headers["location"],
        status="redirect",
    )


def _back(settings: ControlPlaneSettings, return_to: str, **query: str) -> RedirectResponse:
    path = RETURN_PATHS.get(return_to, RETURN_PATHS["connections"])
    qs = "&".join(f"{k}={v}" for k, v in query.items())
    return RedirectResponse(f"{settings.dashboard_url.rstrip('/')}{path}?{qs}", status_code=303)


@router.get("/connections/google_drive/callback", include_in_schema=False)
async def drive_callback(
    request: Request,
    session: SessionDep,
    cipher: CipherDep,
    settings: SettingsDep,
    publisher: PublisherDep,
) -> RedirectResponse:
    """Top-level browser redirect from Google. The user comes from the OAuth state cookie set
    by ``connect`` (no bearer token here); a missing or mismatched state is an error."""
    raw_user = request.session.pop(_SESSION_USER, None)
    return_to = str(request.session.pop(_SESSION_RETURN, "connections"))
    client = _drive_oauth(request, settings)
    if raw_user is None or client is None:
        return _back(settings, return_to, error="google_drive")
    try:
        user_id = uuid.UUID(str(raw_user))
        token = await client.authorize_access_token(request)
    except (ValueError, OAuthError) as exc:
        log.info("drive_connect_failed", error=type(exc).__name__)
        return _back(settings, return_to, error="google_drive")
    user = await session.get(User, user_id)
    refresh = token.get("refresh_token")
    if user is None or user.status != "active" or not refresh:
        log.info("drive_connect_rejected", has_refresh=bool(refresh))
        return _back(settings, return_to, error="google_drive")
    info = token.get("userinfo") or {}
    email = str(info.get("email")).lower() if info.get("email") else None
    await _store_drive(
        session,
        cipher,
        user.id,
        {"mode": "oauth", "refresh_token": refresh, "scopes": [DRIVE_SCOPE]},
        email,
    )
    await record_audit(
        session,
        actor_id=user.id,
        action="connection.connect",
        target_type="user",
        target_id=user.id,
        metadata={"provider": providers.GOOGLE_DRIVE, "mode": "oauth"},
    )
    await session.commit()
    await _publish_drive(publisher, JobType.USER_DRIVE_BACKFILL, user.id)
    return _back(settings, return_to, connected=providers.GOOGLE_DRIVE)


async def _publish_drive(publisher: PublisherDep, job_type: JobType, user_id: uuid.UUID) -> None:
    """Best effort: the scheduler's per-user backfill and reconcile catch up on a lost job."""
    try:
        await publisher.publish_user_drive_job(job_type, user_id)
    except Exception as exc:
        log.warning(
            "user_drive_job_publish_failed", job_type=job_type.value, error=type(exc).__name__
        )


async def _revoke_at_google(refresh_token: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(GOOGLE_REVOKE_URL, data={"token": refresh_token})
    except httpx.HTTPError as exc:
        log.info("drive_revoke_failed", error=type(exc).__name__)


async def _disconnect_drive(
    user_id: uuid.UUID, session: AsyncSession, cipher: SecretsCipher
) -> bool:
    """Revoke at Google and forget the token and connection (the caller commits, then
    publishes the disconnect job that removes this user's fetcher rows and cursor)."""
    row = await session.get(UserDriveConnection, user_id)
    name = portal.drive_secret_name(user_id)
    stored = await get_secret_value(session, cipher, name)
    if row is None and stored is None:
        return False
    if stored is not None:
        token = json.loads(stored)
        if token.get("mode") == "oauth" and token.get("refresh_token"):
            await _revoke_at_google(str(token["refresh_token"]))
        await delete_secret(session, name)
    if row is not None:
        await session.delete(row)
    return True
