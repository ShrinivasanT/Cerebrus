"""The Telegram mode and secret follow RemoteConfig and are read on every request."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI

from cb_common.chat import InboundChatMessage
from cb_common.remote_config import StaticRemoteConfig
from event_receiver.main import create_app
from event_receiver.settings import EventReceiverSettings
from event_receiver.testing import FakePublisher, FakeReceiptStore

SECRET = "tg-secret"
HEADERS = {"x-telegram-bot-api-secret-token": SECRET}


class StubAdapter:
    def to_chat_message(self, update: Mapping[str, Any]) -> InboundChatMessage:
        return InboundChatMessage(
            channel="telegram",
            external_user_id="7",
            conversation_ref="7",
            message_id="1",
            text="hello",
            received_at=datetime.now(UTC),
            dedupe_key=f"telegram:{update['update_id']}",
        )

    @staticmethod
    def callback_query_id(update: Mapping[str, Any]) -> str | None:
        return None


def verify(headers: Mapping[str, str], secret: str) -> bool:
    return headers.get("x-telegram-bot-api-secret-token") == secret


def body(update_id: int = 10) -> bytes:
    return json.dumps({"update_id": update_id, "message": {"text": "hi"}}).encode()


def make(
    remote: StaticRemoteConfig, **settings: Any
) -> tuple[FastAPI, httpx.AsyncClient, FakePublisher]:
    publisher = FakePublisher()
    app = create_app(
        EventReceiverSettings(
            app_env="test",
            database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none",
            rabbitmq_url="amqp://u:p@127.0.0.1:1/",
            **settings,
        ),
        publisher=publisher,
        store=FakeReceiptStore(),
        telegram_adapter=StubAdapter(),
        telegram_verifier=verify,
        remote_config=remote,
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    return app, client, publisher


async def post(c: httpx.AsyncClient, n: int, secret: str = SECRET) -> int:
    headers = {"x-telegram-bot-api-secret-token": secret}
    return (await c.post("/webhooks/telegram", content=body(n), headers=headers)).status_code


async def test_push_enables_rotates_and_disables_webhook() -> None:
    remote = StaticRemoteConfig("event-receiver")
    app, client, publisher = make(remote)
    async with app.router.lifespan_context(app), client as c:
        assert await post(c, 1) == 404

        await remote.push({"telegram.mode": "webhook", "telegram.webhook_secret": SECRET})
        assert app.state.telegram.enabled
        assert await post(c, 2) == 200 and len(publisher.published) == 1
        assert await post(c, 3, "wrong") == 401

        await remote.push({"telegram.mode": "webhook", "telegram.webhook_secret": "rotated"})
        assert await post(c, 4) == 401
        assert await post(c, 5, "rotated") == 200

        await remote.push({"telegram.mode": "off", "telegram.webhook_secret": "rotated"})
        assert await post(c, 6, "rotated") == 404
    assert remote.reports[-1][1] is True


async def test_webhook_without_secret_stays_disabled() -> None:
    remote = StaticRemoteConfig("event-receiver")
    app, client, _ = make(remote)
    async with app.router.lifespan_context(app), client as c:
        await remote.push({"telegram.mode": "webhook"})
        assert not app.state.telegram.enabled
        assert await post(c, 1) == 404


async def test_env_fallback_through_remote_snapshot() -> None:
    remote = StaticRemoteConfig(
        "event-receiver",
        db_values={"telegram.mode": "webhook"},
        env={"TELEGRAM_WEBHOOK_SECRET": SECRET},
        revision=4,
    )
    app, client, publisher = make(remote)
    async with app.router.lifespan_context(app), client as c:
        assert await post(c, 1) == 200 and len(publisher.published) == 1


async def test_env_settings_used_without_remote_revision() -> None:
    remote = StaticRemoteConfig("event-receiver")
    app, client, _ = make(remote, telegram_mode="webhook", telegram_webhook_secret=SECRET)
    async with app.router.lifespan_context(app), client as c:
        assert await post(c, 1) == 200
