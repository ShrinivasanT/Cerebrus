"""Fixtures for event-receiver tests: a registered test connector, fakes, and a client."""

from collections.abc import AsyncIterator, Mapping
from typing import ClassVar

import httpx
import pytest

from cb_connectors.base import WebhookNotice
from cb_connectors.fake import FakeConnector
from cb_connectors.registry import registry
from event_receiver.main import create_app
from event_receiver.settings import EventReceiverSettings
from event_receiver.testing import SECRET, SOURCE_ID, FakePublisher, FakeReceiptStore


class HookConnector(FakeConnector):
    """Accepts a notice when ``x-test-token`` equals the secret."""

    name: ClassVar[str] = "test_hook"

    @classmethod
    def verify_webhook(cls, headers: Mapping[str, str], secret: str) -> WebhookNotice | None:
        if headers.get("x-test-token") != secret:
            return None
        return WebhookNotice(
            source_id=SOURCE_ID,
            channel_id=headers.get("x-test-channel", "chan-1"),
            message_number=int(headers.get("x-test-message", "1")),
            state=headers.get("x-test-state", "change"),
        )


registry.register(HookConnector)


class _Settings(EventReceiverSettings):
    def webhook_secrets(self) -> dict[str, str]:
        return {"test_hook": SECRET}


@pytest.fixture
def settings() -> EventReceiverSettings:
    return _Settings(
        app_env="test",
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none",
        rabbitmq_url="amqp://u:p@127.0.0.1:1/",
    )


@pytest.fixture
def publisher() -> FakePublisher:
    return FakePublisher()


@pytest.fixture
def store() -> FakeReceiptStore:
    return FakeReceiptStore()


@pytest.fixture
async def client(
    settings: EventReceiverSettings, publisher: FakePublisher, store: FakeReceiptStore
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, publisher=publisher, store=store)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c
