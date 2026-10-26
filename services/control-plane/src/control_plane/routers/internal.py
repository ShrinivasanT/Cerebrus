"""Internal config distribution: /internal/v1/config|status/{service} (track CB).

Authenticated with per-service tokens (``settings.config_token``), not user tokens. The nginx
proxy in front of the dashboard returns 404 for /api/internal/, so only the Compose network
reaches these routes. Logs carry the service and revision only.
"""

import hmac
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.sql import func

from cb_common import config_keys
from cb_common.logging import get_logger
from cb_common.models import ServiceStatus, User, UserDriveConnection
from cb_common.remote_config import ConfigPayload, StatusReport
from control_plane import config_service, portal
from control_plane.deps import CipherDep, SessionDep, SettingsDep
from control_plane.secrets_service import get_secret_value

router = APIRouter(prefix="/internal/v1", tags=["internal"])
log = get_logger(__name__)

_ETAG_NUMBER = re.compile(r'^(?:W/)?"(\d+)"$')


def _unauthorized() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, "invalid token", headers={"WWW-Authenticate": "Bearer"}
    )


async def service_auth(
    service: str,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    """Resolve and authenticate the service named in the path: 404 unknown service, 503 no token
    configured for it, 401 bad or missing bearer token. Returns the service name.

    A dependency (not handler code) so authentication runs before body validation."""
    if service not in config_keys.SERVICES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown service")
    expected = settings.config_token(service)
    if expected is None or not expected.get_secret_value():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no token configured")
    scheme, _, presented = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not presented:
        raise _unauthorized()
    if not hmac.compare_digest(presented.strip().encode(), expected.get_secret_value().encode()):
        raise _unauthorized()
    return service


ServiceDep = Annotated[str, Depends(service_auth)]


def _etag(revision: int) -> str:
    return f'"{revision}"'


def _matches(if_none_match: str | None, revision: int) -> bool:
    """True when any entity tag in the header is the current revision (weak tags included)."""
    if not if_none_match:
        return False
    for part in if_none_match.split(","):
        found = _ETAG_NUMBER.match(part.strip())
        if found and int(found.group(1)) == revision:
            return True
    return False


@router.get("/config/{service}", response_model=ConfigPayload)
async def get_config(
    service: ServiceDep,
    session: SessionDep,
    cipher: CipherDep,
    response: Response,
    if_none_match: Annotated[str | None, Header()] = None,
) -> ConfigPayload | Response:
    current = await config_service.get_revision(session)
    if _matches(if_none_match, current):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": _etag(current)})
    payload = await config_service.payload_for(session, cipher, service)
    response.headers["ETag"] = _etag(payload.revision)
    response.headers["Cache-Control"] = "no-store"
    log.info("config_served", service=service, revision=payload.revision)
    return payload


@router.post("/status/{service}", status_code=status.HTTP_204_NO_CONTENT)
async def post_status(service: ServiceDep, body: StatusReport, session: SessionDep) -> Response:
    stmt = pg_insert(ServiceStatus).values(
        service=service,
        revision=body.revision,
        ok=body.ok,
        error_code=body.error_code,
        reported_at=func.now(),
    )
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[ServiceStatus.service],
            set_={
                "revision": stmt.excluded.revision,
                "ok": stmt.excluded.ok,
                "error_code": stmt.excluded.error_code,
                "reported_at": func.now(),
            },
        )
    )
    await session.commit()
    log.info("config_status", service=service, revision=body.revision, ok=body.ok)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Phase 7: users' own Drive credentials, for the brain worker only -----------------------

GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"


async def brain_auth(
    settings: SettingsDep, authorization: Annotated[str | None, Header()] = None
) -> None:
    """The brain's config token (the same one brain-worker and brain-scheduler poll with).
    Without a configured token nothing can authenticate: 401, never a hint about why."""
    expected = settings.config_token(config_keys.BRAIN)
    if expected is None or not expected.get_secret_value():
        raise _unauthorized()
    scheme, _, presented = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not presented:
        raise _unauthorized()
    if not hmac.compare_digest(presented.strip().encode(), expected.get_secret_value().encode()):
        raise _unauthorized()


class DriveCredentialsOut(BaseModel):
    """``fake``: serve ``email`` its slice of the demo corpus. ``oauth``: ``token`` is an
    authorized-user credential (refresh token plus the OAuth client) for Drive read-only."""

    mode: Literal["fake", "oauth"]
    email: str
    token: dict[str, Any] | None = None


class DriveStatusIn(BaseModel):
    ok: bool
    error: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,64}$")


@router.get(
    "/drive-credentials/{user_id}",
    response_model=DriveCredentialsOut,
    dependencies=[Depends(brain_auth)],
)
async def drive_credentials(
    user_id: uuid.UUID, session: SessionDep, cipher: CipherDep, settings: SettingsDep
) -> DriveCredentialsOut:
    """A connected, active user's Drive credentials. 404 otherwise (disconnected, disabled).
    Never logged; the worker keeps them in memory only."""
    row = await session.get(UserDriveConnection, user_id)
    user = await session.get(User, user_id)
    if row is None or row.status == "revoked" or user is None or user.status != "active":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not connected")
    raw = await get_secret_value(session, cipher, portal.drive_secret_name(user_id))
    if raw is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not connected")
    stored = json.loads(raw)
    email = (row.google_email or user.email).lower()
    if stored.get("mode") != "oauth":
        return DriveCredentialsOut(mode="fake", email=email)
    if not settings.google_configured or settings.oidc_client_secret is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "oauth client not configured")
    log.info("drive_credentials_served")
    return DriveCredentialsOut(
        mode="oauth",
        email=email,
        token={
            "type": "authorized_user",
            "client_id": settings.oidc_client_id,
            "client_secret": settings.oidc_client_secret.get_secret_value(),
            "refresh_token": stored["refresh_token"],
            "token_uri": GOOGLE_TOKEN_URI,
            "scopes": stored.get("scopes") or [],
        },
    )


@router.post(
    "/drive-credentials/{user_id}/status",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(brain_auth)],
)
async def drive_status(user_id: uuid.UUID, body: DriveStatusIn, session: SessionDep) -> Response:
    """The worker reports a fetch with this user's token failing (401/403) or working again."""
    row = await session.get(UserDriveConnection, user_id)
    if row is None or row.status == "revoked":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not connected")
    row.status = "connected" if body.ok else "error"
    row.last_error = None if body.ok else (body.error or "fetch_failed")
    row.updated_at = datetime.now(UTC)
    await session.commit()
    log.info("drive_status_reported", ok=body.ok)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
