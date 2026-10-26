"""Idempotent creation of the first admin user."""

import asyncio

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cb_common.logging import get_logger
from cb_common.models import Role, User, UserRole
from control_plane.audit import record_audit
from control_plane.security import hash_password

log = get_logger(__name__)


async def ensure_bootstrap_admin(
    session_factory: async_sessionmaker[AsyncSession], *, email: str, password: str
) -> bool:
    """Create the admin if no user has ``email``. Returns True if one was created.

    An existing user is never modified (the password is not reset). Concurrent starts race on
    the unique email constraint; the loser rolls back and returns False.
    """
    email = email.strip()
    async with session_factory() as session:
        if await session.scalar(select(User.id).where(User.email == email)) is not None:
            return False
        admin_role_id = await session.scalar(select(Role.id).where(Role.name == "admin"))
        if admin_role_id is None:
            raise RuntimeError("role 'admin' is missing; run migrations")
        password_hash = await asyncio.to_thread(hash_password, password)
        user = User(
            email=email,
            name="Bootstrap admin",
            password_hash=password_hash,
            status="active",
            auth_provider="password",
        )
        session.add(user)
        try:
            await session.flush()
            session.add(UserRole(user_id=user.id, role_id=admin_role_id))
            await record_audit(
                session,
                actor_id=None,
                action="bootstrap.admin_created",
                target_type="user",
                target_id=user.id,
                metadata={"email": email},
            )
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return False
    log.info("bootstrap_admin_created")
    return True
