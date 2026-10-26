"""FastAPI dependencies shared by every router.

Transactions: ``get_session`` yields one ``AsyncSession`` per request and does NOT auto-commit.
Handlers that write must ``await session.commit()`` themselves (also before raising an
``HTTPException`` if the writes must survive, e.g. refresh-token reuse revocation). Anything
uncommitted is rolled back when the request ends. This is deliberate: FastAPI may run dependency
teardown after the response is sent, which would make an auto-commit racy for clients.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cb_common.models import User
from control_plane.security import (
    InvalidTokenError,
    SecretsCipher,
    decode_access_token,
)
from control_plane.settings import ControlPlaneSettings
from control_plane.user_views import role_names

_bearer = HTTPBearer(auto_error=False)
ADMIN_ROLE = "admin"


def get_settings(request: Request) -> ControlPlaneSettings:
    settings: ControlPlaneSettings = request.app.state.settings
    return settings


def get_cipher(request: Request) -> SecretsCipher:
    cipher: SecretsCipher = request.app.state.cipher
    return cipher


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise


SettingsDep = Annotated[ControlPlaneSettings, Depends(get_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
CipherDep = Annotated[SecretsCipher, Depends(get_cipher)]


def _unauthorized(detail: str = "not authenticated") -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"}
    )


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    settings: SettingsDep,
    session: SessionDep,
) -> User:
    """Resolve the Bearer JWT to a User row (any status). 401 on any failure."""
    if credentials is None:
        raise _unauthorized()
    try:
        claims = decode_access_token(
            credentials.credentials, settings.jwt_secret.get_secret_value()
        )
    except InvalidTokenError:
        raise _unauthorized("invalid or expired token") from None
    user = await session.get(User, claims.user_id)
    if user is None:
        raise _unauthorized("invalid or expired token")
    return user


async def require_active(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.status != "active":
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"account is {user.status}")
    return user


async def require_admin(
    user: Annotated[User, Depends(require_active)], session: SessionDep
) -> User:
    if ADMIN_ROLE not in await role_names(session, user.id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin role required")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
ActiveUser = Annotated[User, Depends(require_active)]
AdminUser = Annotated[User, Depends(require_admin)]
