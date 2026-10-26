"""Async SQLAlchemy engine and session factory helpers."""

from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(url: str, **kw: Any) -> AsyncEngine:
    kw.setdefault("pool_pre_ping", True)
    return create_async_engine(url, **kw)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
