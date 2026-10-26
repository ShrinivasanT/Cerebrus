"""Login rate limiting: per client IP via slowapi, per email via ``limits`` directly."""

from fastapi import Request
from fastapi.responses import JSONResponse
from limits import parse
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

# TODO(phase-6): in-memory storage is per-process; use Redis if running several replicas.
limiter = Limiter(key_func=get_remote_address, storage_uri="memory://")

LOGIN_IP_LIMIT = "10/minute"
_EMAIL_LIMIT = parse("5/minute")
_email_storage = MemoryStorage()
_email_limiter = FixedWindowRateLimiter(_email_storage)


def email_rate_limited(email: str) -> bool:
    """Count one attempt for ``email`` (normalized) and report whether it is over the limit."""
    return not _email_limiter.hit(_EMAIL_LIMIT, "login-email", email.strip().lower())


def reset_rate_limits() -> None:
    limiter.reset()
    _email_storage.reset()


def rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        {"detail": "too many requests"}, status_code=429, headers={"Retry-After": "60"}
    )
