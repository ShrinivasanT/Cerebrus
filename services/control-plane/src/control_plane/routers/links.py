"""Self-service chat linking: one-time link codes and the caller's linked identities."""

import hashlib
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response, status
from slowapi.util import get_remote_address
from sqlalchemy import delete, func, or_, select

from cb_common.linking import (
    LINK_CODE_TTL_MINUTES,
    MAX_LIVE_CODES_PER_USER,
    generate_link_code,
    hash_link_code,
)
from cb_common.models import Identity, LinkCode
from control_plane import portal
from control_plane.audit import record_audit
from control_plane.deps import CurrentUser, SessionDep, SettingsDep
from control_plane.ratelimit import limiter
from control_plane.schemas.links import LinkCodeCreate, LinkCodeOut, MyIdentityOut

router = APIRouter(prefix="/me", tags=["me"])

LINK_CODE_LIMIT = "10/hour"


def _user_key(request: Request) -> str:
    """Rate-limit key: a hash of the caller's bearer token, else the client IP.

    The key func runs before authentication, so it must not trust anything inside the token:
    keying on an unverified ``sub`` would let anyone exhaust another user's bucket. A hash of
    the whole token is unforgeable for other users (and the route still authenticates it).
    """
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() == "bearer" and token:
        return "token:" + hashlib.sha256(token.encode()).hexdigest()[:32]
    return get_remote_address(request)


@router.post("/link-codes", status_code=status.HTTP_201_CREATED)
@limiter.limit(LINK_CODE_LIMIT, key_func=_user_key)
async def create_link_code(
    request: Request,
    body: LinkCodeCreate,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
) -> LinkCodeOut:
    if user.status == "disabled":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")
    now = datetime.now(UTC)
    await session.execute(
        delete(LinkCode).where(
            LinkCode.user_id == user.id,
            or_(LinkCode.expires_at <= now, LinkCode.used_at.is_not(None)),
        )
    )
    live = await session.scalar(
        select(func.count()).select_from(LinkCode).where(LinkCode.user_id == user.id)
    )
    if (live or 0) >= MAX_LIVE_CODES_PER_USER:
        await session.commit()  # keep the purge
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many live link codes")
    code = generate_link_code()
    code_hash = hash_link_code(code)
    assert code_hash is not None
    expires_at = now + timedelta(minutes=LINK_CODE_TTL_MINUTES)
    session.add(
        LinkCode(user_id=user.id, channel=body.channel, code_hash=code_hash, expires_at=expires_at)
    )
    await record_audit(
        session,
        actor_id=user.id,
        action="link_code.create",
        target_type="user",
        target_id=user.id,
        metadata={"channel": body.channel},
    )
    await session.commit()
    bot = await portal.telegram_bot_username(settings)
    return LinkCodeOut(
        code=code,
        expires_at=expires_at,
        instructions=(
            f"Send this message to the Telegram bot within {LINK_CODE_TTL_MINUTES} minutes: "
            f"/link {code}"
        ),
        deep_link=f"https://t.me/{bot}?start={code}" if bot else None,
    )


@router.get("/identities")
async def my_identities(user: CurrentUser, session: SessionDep) -> list[MyIdentityOut]:
    rows = await session.scalars(
        select(Identity).where(Identity.user_id == user.id).order_by(Identity.created_at)
    )
    return [MyIdentityOut(provider=i.provider, created_at=i.created_at) for i in rows]


@router.delete("/identities/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_identity(provider: str, user: CurrentUser, session: SessionDep) -> Response:
    result = await session.execute(
        delete(Identity).where(Identity.user_id == user.id, Identity.provider == provider)
    )
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise HTTPException(status.HTTP_404_NOT_FOUND, "identity not found")
    await record_audit(
        session,
        actor_id=user.id,
        action="identity.unlink",
        target_type="user",
        target_id=user.id,
        metadata={"provider": provider, "via": "api"},
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
