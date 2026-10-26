"""Shared fixtures: a handler wired to in-memory fakes."""

from __future__ import annotations

import pytest

from agent.handler import HandlerConfig, MessageHandler
from agent.testing import (
    FakeBrain,
    FakeRunner,
    FakeSessionFactory,
    FakeStores,
    Recorder,
    StubToolGateway,
)
from agent.tools.catalog import ALL_TOOLKITS


@pytest.fixture
def stores() -> FakeStores:
    return FakeStores()


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def sessions() -> FakeSessionFactory:
    return FakeSessionFactory()


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


@pytest.fixture
def gateway() -> StubToolGateway:
    return StubToolGateway()


@pytest.fixture
def make_handler(stores: FakeStores, runner: FakeRunner, sessions: FakeSessionFactory):  # type: ignore[no-untyped-def]
    def build(
        config: HandlerConfig | None = None, tool_gateway: StubToolGateway | None = None
    ) -> MessageHandler:
        return MessageHandler(
            session_factory=sessions,
            brain=FakeBrain(),
            answerer=None,  # type: ignore[arg-type]
            config=config or HandlerConfig(),
            run_question=runner,
            stores_factory=stores.factory,
            tool_gateway=tool_gateway,
        )

    return build


@pytest.fixture
def make_tool_handler(make_handler, gateway: StubToolGateway):  # type: ignore[no-untyped-def]
    """A handler with every toolkit enabled and the stub gateway."""

    def build(**overrides: object) -> MessageHandler:
        config = HandlerConfig(toolkits=ALL_TOOLKITS, **overrides)  # type: ignore[arg-type]
        return make_handler(config, gateway)

    return build
