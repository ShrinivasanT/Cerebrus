"""Fakes for brain-api tests: a session factory that needs no database."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from brain.access import ChunkHit, GraphResult
from brain_api.settings import BrainApiSettings
from cb_policy import AccessContext, Principal, SourceGrant, deny_all

USER_ID = UUID("22222222-2222-2222-2222-222222222222")
TOKEN = "unit-test-token"


class FakeSession:
    def __init__(self) -> None:
        self.began = 0
        self.executed = 0

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        self.began += 1
        yield

    async def execute(self, *_: Any, **__: Any) -> None:
        self.executed += 1


class FakeSessionFactory:
    def __init__(self) -> None:
        self.sessions: list[FakeSession] = []

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[FakeSession]:
        session = FakeSession()
        self.sessions.append(session)
        yield session


def full_context(user_id: UUID | None = USER_ID) -> AccessContext:
    return AccessContext(
        user_id=user_id,
        status="active",
        principals=frozenset({Principal(type="anyone", id="")}),
        grants=frozenset({SourceGrant(source_type="google_drive", levels=frozenset({"public"}))}),
    )


AUTH = {"Authorization": f"Bearer {TOKEN}"}


class Backend:
    """Records what the routes asked of the access layer and returns canned answers."""

    def __init__(self) -> None:
        self.ctx: AccessContext = full_context()
        self.hits: list[ChunkHit] = []
        self.allowed: set[UUID] = set()
        self.graph = GraphResult(entities=[], relations=[])
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def empty_ctx(self) -> None:
        self.ctx = deny_all(USER_ID)


def make_settings(**overrides: Any) -> BrainApiSettings:
    values: dict[str, Any] = {
        "app_env": "test",
        "database_url": "postgresql+asyncpg://u:p@127.0.0.1:1/none",
        "rabbitmq_url": "amqp://u:p@127.0.0.1:1/",
        "brain_api_token": TOKEN,
    }
    values.update(overrides)
    return BrainApiSettings(**values)
