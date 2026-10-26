"""Access JWTs (HS256) and opaque refresh tokens.

Refresh token rotation (revoke the old row, issue a new one, detect reuse) is
performed in the DB layer; this module only generates and hashes tokens.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

ALGORITHM = "HS256"
ACCESS_TOKEN_TYPE = "access"
ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=14)
_REQUIRED_CLAIMS = ["sub", "iat", "exp", "jti", "typ"]


class InvalidTokenError(Exception):
    """The token is malformed, expired, tampered with, or otherwise unacceptable."""


@dataclass(frozen=True, slots=True)
class AccessTokenClaims:
    user_id: uuid.UUID
    issued_at: datetime
    expires_at: datetime
    jti: str


def create_access_token(
    user_id: uuid.UUID,
    secret: str,
    ttl: timedelta = ACCESS_TOKEN_TTL,
    *,
    now: datetime | None = None,
) -> str:
    issued = now or datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": int(issued.timestamp()),
        "exp": int((issued + ttl).timestamp()),
        "jti": uuid.uuid4().hex,
        "typ": ACCESS_TOKEN_TYPE,
    }
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def decode_access_token(
    token: str, secret: str, *, now: datetime | None = None
) -> AccessTokenClaims:
    """Validate signature, expiry, type and required claims."""
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            options={"require": _REQUIRED_CLAIMS, "verify_exp": False, "verify_iat": False},
        )
        exp = int(payload["exp"])
        iat = int(payload["iat"])
        current = (now or datetime.now(UTC)).timestamp()
        if current >= exp:
            raise InvalidTokenError("token expired")
        if payload["typ"] != ACCESS_TOKEN_TYPE:
            raise InvalidTokenError("wrong token type")
        return AccessTokenClaims(
            user_id=uuid.UUID(str(payload["sub"])),
            issued_at=datetime.fromtimestamp(iat, UTC),
            expires_at=datetime.fromtimestamp(exp, UTC),
            jti=str(payload["jti"]),
        )
    except InvalidTokenError:
        raise
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise InvalidTokenError("invalid token") from exc


def hash_refresh_token(plain: str) -> str:
    """Deterministic sha256 hex digest; only this is stored server-side."""
    return hashlib.sha256(plain.encode()).hexdigest()


def generate_refresh_token() -> tuple[str, str]:
    """Return ``(plain, sha256_hex_hash)``. Hand out plain once; store the hash."""
    plain = secrets.token_urlsafe(48)
    return plain, hash_refresh_token(plain)


def refresh_token_expiry(now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)) + REFRESH_TOKEN_TTL
