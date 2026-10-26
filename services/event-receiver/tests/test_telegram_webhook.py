"""POST /webhooks/telegram with an injected adapter and verifier (no real Telegram code)."""

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from cb_channels.telegram import IgnoreUpdate
from cb_common.chat import INBOUND_MESSAGES_QUEUE, InboundChatMessage, parse_inbound
from event_receiver.main import create_app
from event_receiver.settings import EventReceiverSettings
from event_receiver.testing import FakePublisher, FakeReceiptStore

TG_SECRET = "tg-secret"


class StubAdapter:
    def to_chat_message(self, update: Mapping[str, Any]) -> InboundChatMessage:
        cb = update.get("callback_query")
        if cb is not None:
            return InboundChatMessage(
                channel="telegram",
                external_user_id="7",
                conversation_ref="7",
                message_id="1",
                text="",
                received_at=datetime.now(UTC),
                dedupe_key=f"telegram:{update['update_id']}",
                kind="callback",
                callback_data=cb["data"],
            )
        if "message" not in update:
            raise IgnoreUpdate("not a message")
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
        cb = update.get("callback_query")
        return str(cb["id"]) if cb else None


def stub_verify(headers: Mapping[str, str], secret: str) -> bool:
    return headers.get("x-telegram-bot-api-secret-token") == secret


def make_settings(mode: str = "webhook", secret: str | None = TG_SECRET) -> EventReceiverSettings:
    return EventReceiverSettings(
        app_env="test",
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none",
        rabbitmq_url="amqp://u:p@127.0.0.1:1/",
        telegram_mode=mode,  # type: ignore[arg-type]
        telegram_webhook_secret=SecretStr(secret) if secret else None,
    )


def make_client(
    publisher: FakePublisher, store: FakeReceiptStore, settings: EventReceiverSettings
) -> httpx.AsyncClient:
    app = create_app(
        settings,
        publisher=publisher,
        store=store,
        telegram_adapter=StubAdapter(),
        telegram_verifier=stub_verify,
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


HEADERS = {"x-telegram-bot-api-secret-token": TG_SECRET}


def body(update_id: int = 10, kind: str = "message") -> bytes:
    return json.dumps({"update_id": update_id, kind: {"text": "hi"}}).encode()


@pytest.mark.parametrize(
    ("mode", "secret"), [("fake", TG_SECRET), ("polling", TG_SECRET), ("webhook", None)]
)
async def test_disabled_is_404(
    publisher: FakePublisher, store: FakeReceiptStore, mode: str, secret: str | None
) -> None:
    async with make_client(publisher, store, make_settings(mode, secret)) as c:
        resp = await c.post("/webhooks/telegram", content=body(), headers=HEADERS)
    assert resp.status_code == 404
    assert publisher.published == []


async def test_bad_secret_is_401(publisher: FakePublisher, store: FakeReceiptStore) -> None:
    async with make_client(publisher, store, make_settings()) as c:
        resp = await c.post(
            "/webhooks/telegram", content=body(), headers={"x-telegram-bot-api-secret-token": "x"}
        )
    assert resp.status_code == 401
    assert publisher.published == []


@pytest.mark.parametrize("raw", [b"not json", b"[1]", b'{"foo": 1}', b'{"update_id": "x"}'])
async def test_invalid_body_is_400(
    publisher: FakePublisher, store: FakeReceiptStore, raw: bytes
) -> None:
    async with make_client(publisher, store, make_settings()) as c:
        resp = await c.post("/webhooks/telegram", content=raw, headers=HEADERS)
    assert resp.status_code == 400
    assert publisher.published == []


async def test_ignored_update_is_200_without_publish(
    publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    async with make_client(publisher, store, make_settings()) as c:
        resp = await c.post(
            "/webhooks/telegram", content=body(kind="edited_channel_post"), headers=HEADERS
        )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert publisher.published == []
    assert store.committed == set()


async def test_publishes_once_and_dedupes(
    publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    async with make_client(publisher, store, make_settings()) as c:
        for _ in range(2):
            resp = await c.post("/webhooks/telegram", content=body(10), headers=HEADERS)
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}
        await c.post("/webhooks/telegram", content=body(11), headers=HEADERS)
    assert len(publisher.published) == 2
    assert publisher.queues == [INBOUND_MESSAGES_QUEUE] * 2
    msg = parse_inbound(publisher.published[0])
    assert msg is not None
    assert msg.dedupe_key == "telegram:10"
    assert ("telegram", 10) in store.committed


async def test_publish_failure_is_503_and_not_committed(
    publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    publisher.fail = True
    async with make_client(publisher, store, make_settings()) as c:
        resp = await c.post("/webhooks/telegram", content=body(), headers=HEADERS)
        assert resp.status_code == 503
        assert store.committed == set()
        publisher.fail = False
        resp = await c.post("/webhooks/telegram", content=body(), headers=HEADERS)
    assert resp.status_code == 200
    assert len(publisher.published) == 1


async def test_real_adapter_and_verifier(publisher: FakePublisher, store: FakeReceiptStore) -> None:
    """Uses the real cb_channels.telegram implementation (fails while it is a stub)."""
    app = create_app(make_settings(), publisher=publisher, store=store)
    update = {
        "update_id": 42,
        "message": {
            "message_id": 5,
            "date": 1_700_000_000,
            "chat": {"id": 7, "type": "private"},
            "from": {"id": 7, "is_bot": False, "first_name": "A"},
            "text": "hello",
        },
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        bad = await c.post(
            "/webhooks/telegram", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "no"}
        )
        ok = await c.post(
            "/webhooks/telegram",
            json=update,
            headers={"X-Telegram-Bot-Api-Secret-Token": TG_SECRET},
        )
    assert bad.status_code == 401
    assert ok.status_code == 200
    msg = parse_inbound(publisher.published[0])
    assert msg is not None
    assert msg.dedupe_key == "telegram:42"
    assert msg.text == "hello"


def callback_body(update_id: int = 30) -> bytes:
    cb = {"id": "cbq-1", "data": "a:1", "from": {"id": 7}, "message": {"message_id": 1}}
    return json.dumps({"update_id": update_id, "callback_query": cb}).encode()


async def test_callback_is_published_and_answered_in_response(
    publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    async with make_client(publisher, store, make_settings()) as c:
        resp = await c.post("/webhooks/telegram", content=callback_body(), headers=HEADERS)
        dup = await c.post("/webhooks/telegram", content=callback_body(), headers=HEADERS)
    assert resp.status_code == 200
    assert resp.json() == {"method": "answerCallbackQuery", "callback_query_id": "cbq-1"}
    assert dup.json() == {"ok": True}
    assert len(publisher.published) == 1
    assert publisher.queues == [INBOUND_MESSAGES_QUEUE]
    msg = parse_inbound(publisher.published[0])
    assert msg is not None
    assert msg.kind == "callback" and msg.callback_data == "a:1" and msg.text == ""


async def test_callback_publish_failure_is_503(
    publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    publisher.fail = True
    async with make_client(publisher, store, make_settings()) as c:
        resp = await c.post("/webhooks/telegram", content=callback_body(), headers=HEADERS)
    assert resp.status_code == 503
    assert store.committed == set()
