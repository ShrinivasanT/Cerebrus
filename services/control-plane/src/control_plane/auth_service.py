"""Token issuing and refresh-token revocation shared by the auth routes."""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException, Response, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cb_common.models import RefreshToken, User
from control_plane.ratelimit import email_rate_limited
from control_plane.schemas.auth import TokenPair
from control_plane.security import (
    REFRESH_TOKEN_TTL,
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    needs_rehash,
    refresh_token_expiry,
    verify_password,
)
from control_plane.settings import ControlPlaneSettings


async def issue_token_pair(
    session: AsyncSession, user_id: uuid.UUID, settings: ControlPlaneSettings
) -> TokenPair:
    """Create an access JWT and a new stored refresh token. Caller commits."""
    ttl = timedelta(minutes=settings.access_token_ttl_minutes)
    access = create_access_token(user_id, settings.jwt_secret.get_secret_value(), ttl)
    plain, token_hash = generate_refresh_token()
    session.add(
        RefreshToken(user_id=user_id, token_hash=token_hash, expires_at=refresh_token_expiry())
    )
    return TokenPair(
        access_token=access,
        refresh_token=plain,
        expires_in=int(ttl.total_seconds()),
    )


async def revoke_all_refresh_tokens(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Revoke every live refresh token of a user (e.g. on reuse detection or disabling)."""
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


_INVALID_CREDENTIALS = "invalid credentials"
_DUMMY_HASH = hash_password("not-a-real-password")


async def authenticate_password(session: AsyncSession, email: str, password: str) -> User:
    """Check a password login (email rate limit, constant-ish cost, disabled accounts).

    Raises 429/401/403 ``HTTPException``. Rehashes outdated hashes in place; caller commits.
    """
    email = email.strip().lower()
    if email_rate_limited(email):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many requests")

    user = await session.scalar(select(User).where(User.email == email))
    candidate = user.password_hash if user and user.auth_provider == "password" else None
    # Always run one argon2 verification so unknown emails cost about the same as wrong passwords.
    ok = await asyncio.to_thread(verify_password, candidate or _DUMMY_HASH, password)
    if user is None or candidate is None or not ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, _INVALID_CREDENTIALS)
    if user.status == "disabled":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")
    if needs_rehash(candidate):
        user.password_hash = await asyncio.to_thread(hash_password, password)
    return user


@dataclass(frozen=True, slots=True)
class RefreshResult:
    """Outcome of presenting a refresh token. ``pair``/``user`` are set only for ``ok``;
    ``user_id`` is set for ``reuse`` (so the caller can audit)."""

    outcome: Literal["ok", "invalid", "reuse", "disabled"]
    pair: TokenPair | None = None
    user: User | None = None
    user_id: uuid.UUID | None = None


async def rotate_refresh_token(
    session: AsyncSession, plain: str, settings: ControlPlaneSettings
) -> RefreshResult:
    """Rotate: revoke the presented token and issue a new pair.

    A replayed revoked token revokes the user's whole family (not committed here; the caller
    audits and commits for ``reuse``).
    """
    token = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(plain))
        .with_for_update()
    )
    if token is None:
        return RefreshResult("invalid")
    if token.revoked_at is not None:
        await revoke_all_refresh_tokens(session, token.user_id)
        return RefreshResult("reuse", user_id=token.user_id)
    if token.expires_at <= datetime.now(UTC):
        return RefreshResult("invalid")
    user = await session.get(User, token.user_id)
    if user is None:
        return RefreshResult("invalid")
    if user.status == "disabled":
        return RefreshResult("disabled", user_id=user.id)
    token.revoked_at = datetime.now(UTC)
    pair = await issue_token_pair(session, user.id, settings)
    return RefreshResult("ok", pair=pair, user=user, user_id=user.id)


async def revoke_refresh_token(session: AsyncSession, plain: str) -> uuid.UUID | None:
    """Revoke one live refresh token; returns its user id, or None if unknown or already revoked."""
    token = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(plain))
    )
    if token is None or token.revoked_at is not None:
        return None
    token.revoked_at = datetime.now(UTC)
    return token.user_id


REFRESH_COOKIE = "cb_refresh"


def set_refresh_cookie(response: Response, plain: str, settings: ControlPlaneSettings) -> None:
    """httpOnly, SameSite=Strict cookie scoped to the session endpoints (as the browser sees
    them behind the /api proxy); Secure when the dashboard is served over https."""
    response.set_cookie(
        REFRESH_COOKIE,
        plain,
        max_age=int(REFRESH_TOKEN_TTL.total_seconds()),
        path=settings.session_cookie_path,
        secure=settings.dashboard_url.startswith("https"),
        httponly=True,
        samesite="strict",
    )


def clear_refresh_cookie(response: Response, settings: ControlPlaneSettings) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=settings.session_cookie_path,
        secure=settings.dashboard_url.startswith("https"),
        httponly=True,
        samesite="strict",
    )
