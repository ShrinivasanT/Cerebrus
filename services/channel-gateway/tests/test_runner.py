import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from cb_channels.telegram import TelegramApiError
from cb_common.chat import (
    INBOUND_MESSAGES_QUEUE,
    OUTBOUND_REPLIES_QUEUE,
    Button,
    OutboundReply,
    outbound_envelope,
    parse_inbound,
)
from cb_common.queue import MessageEnvelope
from channel_gateway.runner import Runner, backoff_delay
from channel_gateway.testing import FakeQueue, StubAdapter, StubTelegramClient, make_settings


def update(uid: int, text: str | None = "hello", chat_id: int = 7) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "message_id": uid + 100,
        "from": {"id": chat_id},
        "chat": {"id": chat_id, "type": "private"},
    }
    if text is not None:
        msg["text"] = text
    return {"update_id": uid, "message": msg}


def build(**settings: object) -> tuple[Runner, FakeQueue, StubTelegramClient, list[float]]:
    queue, client = FakeQueue(), StubTelegramClient()
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    runner = Runner(make_settings(**settings), queue, client, StubAdapter(client), sleep=fake_sleep)
    return runner, queue, client, sleeps


def reply_envelope(text: str = "answer", reply_to: str | None = "5") -> MessageEnvelope:
    return outbound_envelope(
        OutboundReply(channel="telegram", conversation_ref="7", reply_to=reply_to, text=text)
    )


async def test_poll_once_publishes_and_advances_offset() -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    client.updates = [update(10, "a"), update(11, "b")]
    assert await runner.poll_once() == 2
    assert runner.offset == 12
    assert [q for q, _ in queue.published] == [INBOUND_MESSAGES_QUEUE] * 2
    msg = parse_inbound(queue.published[0][1])
    assert msg is not None and msg.dedupe_key == "telegram:10" and msg.text == "a"
    assert [c for c in client.calls if c[0] == "send_chat_action"] == [
        ("send_chat_action", ("7", "typing")),
        ("send_chat_action", ("7", "typing")),
    ]
    await runner.poll_once()
    assert client.get_updates_offsets == [None, 12]


async def test_publish_failure_does_not_advance_offset() -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    client.updates = [update(10)]
    queue.fail_publish = True
    with pytest.raises(RuntimeError):
        await runner.poll_once()
    assert runner.offset is None


async def test_partial_batch_keeps_offset_of_published() -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    client.updates = [update(10), update(11)]
    real_publish = queue.publish
    calls = 0

    async def flaky(q: str, m: MessageEnvelope) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("down")
        await real_publish(q, m)

    queue.publish = flaky  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await runner.poll_once()
    assert runner.offset == 11


async def test_ignored_update_skipped_but_offset_advances() -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    client.updates = [update(10, text=None), update(11)]
    assert await runner.poll_once() == 1
    assert runner.offset == 12
    assert len(queue.published) == 1


async def test_poll_loop_backs_off_with_retry_after_then_exponential() -> None:
    runner, _, client, sleeps = build(telegram_mode="polling", telegram_bot_token="t")
    client.errors = [
        TelegramApiError(429, "slow down", retry_after=7),
        TelegramApiError(500, "boom"),
        TelegramApiError(0, "network error"),
    ]
    stop = RuntimeError("stop")
    original = runner.poll_once
    calls = 0

    async def limited() -> int:
        nonlocal calls
        calls += 1
        if calls > 3:
            raise stop
        return await original()

    runner.poll_once = limited  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        # the final generic failure sleeps; make that sleep cancel the loop
        async def cancelling_sleep(s: float) -> None:
            sleeps.append(s)
            if len(sleeps) == 4:
                raise asyncio.CancelledError

        runner._sleep = cancelling_sleep
        await runner._poll_loop()
    assert sleeps == [7.0, 2.0, 4.0, 8.0]


def test_backoff_delay() -> None:
    assert backoff_delay(1) == 1
    assert backoff_delay(3) == 4
    assert backoff_delay(20) == 60
    assert backoff_delay(1, retry_after=9) == 9


async def test_polling_start_deletes_webhook_and_consumes() -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    await runner.start()
    try:
        assert ("delete_webhook", ()) in client.calls
        assert OUTBOUND_REPLIES_QUEUE in queue.handlers
    finally:
        await runner.stop()
    assert queue.cancelled == [f"tag-{OUTBOUND_REPLIES_QUEUE}"]
    assert client.closed


async def test_webhook_start_sets_webhook_without_polling() -> None:
    runner, _, client, _ = build(
        telegram_mode="webhook",
        telegram_bot_token="t",
        telegram_webhook_secret="sec",
        event_receiver_public_url="https://bot.example.com/",
    )
    await runner.start()
    await asyncio.sleep(0)
    await runner.stop()
    assert client.calls == [("set_webhook", ("https://bot.example.com/webhooks/telegram", "sec"))]
    assert client.get_updates_offsets == []


async def test_fake_start_does_nothing_with_telegram() -> None:
    runner, queue, client, _ = build()
    await runner.start()
    await runner.stop()
    assert client.calls == []
    assert OUTBOUND_REPLIES_QUEUE in queue.handlers


async def test_outbound_sends_via_adapter() -> None:
    runner, _, client, _ = build()
    await runner.handle_outbound(reply_envelope())
    assert client.calls == [("send_message", ("7", "5", None))]


@pytest.mark.parametrize("status", [429, 500, 0])
async def test_outbound_retryable_error_reraises(status: int) -> None:
    runner, _, client, _ = build()
    client.send_error = TelegramApiError(status, "x", retry_after=1)
    with pytest.raises(TelegramApiError):
        await runner.handle_outbound(reply_envelope())


@pytest.mark.parametrize("status", [400, 403])
async def test_outbound_drops_blocked_and_bad_requests(status: int) -> None:
    runner, _, client, _ = build()
    client.send_error = TelegramApiError(status, "Forbidden: bot was blocked")
    await runner.handle_outbound(reply_envelope())


async def test_outbound_ignores_other_types_and_channels() -> None:
    runner, _, client, _ = build()
    await runner.handle_outbound(MessageEnvelope.new("something.else", {}))
    other = OutboundReply(channel="slack", conversation_ref="1", reply_to=None, text="x")
    await runner.handle_outbound(outbound_envelope(other))
    assert client.calls == []


def callback_update(uid: int, data: str = "a:1", cb_id: str = "cb1") -> dict[str, Any]:
    return {
        "update_id": uid,
        "callback_query": {
            "id": cb_id,
            "from": {"id": 7},
            "message": {"message_id": 55, "chat": {"id": 7, "type": "private"}},
            "data": data,
        },
    }


async def test_callback_is_published_then_answered_without_typing() -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    client.updates = [callback_update(20)]
    order: list[str] = []
    real_publish = queue.publish

    async def tracking(q: str, m: MessageEnvelope) -> None:
        order.append("publish")
        await real_publish(q, m)

    queue.publish = tracking  # type: ignore[method-assign]
    real_answer = client.answer_callback_query

    async def answer(callback_query_id: str, text: str | None = None) -> None:
        order.append("answer")
        await real_answer(callback_query_id, text)

    client.answer_callback_query = answer  # type: ignore[method-assign]
    assert await runner.poll_once() == 1
    assert order == ["publish", "answer"]
    assert client.calls == [("answer_callback_query", ("cb1",))]
    msg = parse_inbound(queue.published[0][1])
    assert msg is not None
    assert msg.kind == "callback" and msg.callback_data == "a:1" and msg.message_id == "55"
    assert runner.offset == 21


async def test_callback_answer_failure_is_best_effort(caplog: pytest.LogCaptureFixture) -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    client.updates = [callback_update(20), update(21)]
    client.answer_error = TelegramApiError(400, "query is too old")
    assert await runner.poll_once() == 2
    assert runner.offset == 22
    assert len(queue.published) == 2


async def test_callback_publish_failure_is_not_answered() -> None:
    runner, queue, client, _ = build(telegram_mode="polling", telegram_bot_token="t")
    client.updates = [callback_update(20)]
    queue.fail_publish = True
    with pytest.raises(RuntimeError):
        await runner.poll_once()
    assert client.calls == []
    assert runner.offset is None


def buttons() -> list[list[Button]]:
    return [
        [Button(text="Approve", callback_data="a:1"), Button(text="Reject", callback_data="r:1")]
    ]


async def test_outbound_send_passes_buttons() -> None:
    runner, _, client, _ = build()
    reply = OutboundReply(
        channel="telegram",
        conversation_ref="7",
        reply_to="5",
        text="ok?",
        kind="approval",
        buttons=buttons(),
    )
    await runner.handle_outbound(outbound_envelope(reply))
    [(name, (chat, reply_to, markup))] = client.calls
    assert (name, chat, reply_to) == ("send_message", "7", "5")
    assert markup is not None
    assert markup["inline_keyboard"][0][0]["text"] == "Approve"


async def test_outbound_edit_ignores_reply_to() -> None:
    runner, _, client, _ = build()
    reply = OutboundReply(
        channel="telegram", conversation_ref="7", reply_to="5", text="done", edit_message_id="9"
    )
    await runner.handle_outbound(outbound_envelope(reply))
    assert client.calls == [("edit_message_text", ("7", "9", None))]


@pytest.mark.parametrize("status", [400, 403])
async def test_outbound_edit_drops_blocked(status: int) -> None:
    runner, _, client, _ = build()
    client.send_error = TelegramApiError(status, "gone")
    reply = OutboundReply(
        channel="telegram", conversation_ref="7", reply_to=None, text="x", edit_message_id="9"
    )
    await runner.handle_outbound(outbound_envelope(reply))


async def test_outbound_edit_retryable_error_reraises() -> None:
    runner, _, client, _ = build()
    client.send_error = TelegramApiError(500, "x")
    reply = OutboundReply(
        channel="telegram", conversation_ref="7", reply_to=None, text="x", edit_message_id="9"
    )
    with pytest.raises(TelegramApiError):
        await runner.handle_outbound(outbound_envelope(reply))


def test_datetime_import_used() -> None:
    assert datetime.now(UTC).tzinfo is not None
