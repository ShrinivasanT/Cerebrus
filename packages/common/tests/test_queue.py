import json
import os
import uuid
from typing import Any
from unittest.mock import AsyncMock

import aio_pika
import pytest

from cb_common.logging import trace_id_var
from cb_common.queue import MessageEnvelope, QueueClient, process_delivery


class FakeMessage:
    def __init__(self, body: bytes, headers: dict[str, Any] | None = None) -> None:
        self.body = body
        self.headers = headers or {}
        self.message_id = "mid-1"
        self.ack = AsyncMock()
        self.nack = AsyncMock()


def envelope() -> MessageEnvelope:
    return MessageEnvelope.new("test", {"k": "v"}, trace_id="trace-xyz")


def msg_for(env: MessageEnvelope, headers: dict[str, Any] | None = None) -> FakeMessage:
    return FakeMessage(env.model_dump_json().encode(), headers)


def test_envelope_roundtrip() -> None:
    env = envelope()
    back = MessageEnvelope.model_validate(json.loads(env.model_dump_json()))
    assert back == env
    assert isinstance(back.id, uuid.UUID)
    assert back.created_at.utcoffset() is not None


def test_envelope_trace_fallback() -> None:
    token = trace_id_var.set("ctx-trace")
    try:
        assert MessageEnvelope.new("t", {}).trace_id == "ctx-trace"
    finally:
        trace_id_var.reset(token)
    assert len(MessageEnvelope.new("t", {}).trace_id) == 32


async def test_success_acks() -> None:
    seen: list[str | None] = []

    async def handler(e: MessageEnvelope) -> None:
        seen.append(trace_id_var.get())

    m, ex = msg_for(envelope()), AsyncMock()
    await process_delivery(m, handler, ex, "q", 3)  # type: ignore[arg-type]
    m.ack.assert_awaited_once()
    m.nack.assert_not_awaited()
    ex.publish.assert_not_awaited()
    assert seen == ["trace-xyz"]
    assert trace_id_var.get() is None


async def failing(_: MessageEnvelope) -> None:
    raise RuntimeError("nope")


@pytest.mark.parametrize(
    ("headers", "expected"), [({}, 1), ({"x-retry-count": 1}, 2), ({"x-retry-count": 2}, 3)]
)
async def test_failure_republishes_to_retry(headers: dict[str, Any], expected: int) -> None:
    m, ex = msg_for(envelope(), headers), AsyncMock()
    await process_delivery(m, failing, ex, "ingestion_jobs", 3)  # type: ignore[arg-type]
    ex.publish.assert_awaited_once()
    sent = ex.publish.await_args.args[0]
    assert ex.publish.await_args.kwargs["routing_key"] == f"ingestion_jobs.retry.{expected}"
    assert sent.headers["x-retry-count"] == expected
    assert sent.body == m.body
    assert sent.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    m.ack.assert_awaited_once()
    m.nack.assert_not_awaited()


async def test_max_retries_dead_letters() -> None:
    m, ex = msg_for(envelope(), {"x-retry-count": 3}), AsyncMock()
    await process_delivery(m, failing, ex, "q", 3)  # type: ignore[arg-type]
    m.nack.assert_awaited_once_with(requeue=False)
    m.ack.assert_not_awaited()
    ex.publish.assert_not_awaited()


@pytest.mark.parametrize("body", [b"not json", b'{"id": "nope"}', b"[]"])
async def test_bad_message_goes_to_dlq(body: bytes) -> None:
    m, ex, handler = FakeMessage(body), AsyncMock(), AsyncMock()
    await process_delivery(m, handler, ex, "q", 3)  # type: ignore[arg-type]
    m.nack.assert_awaited_once_with(requeue=False)
    handler.assert_not_awaited()
    ex.publish.assert_not_awaited()


async def test_publish_requires_connect() -> None:
    with pytest.raises(RuntimeError):
        await QueueClient("amqp://x").publish("q", envelope())


# --- integration -----------------------------------------------------------

RABBIT_URL = os.environ.get("TEST_RABBITMQ_URL")
needs_rabbit = pytest.mark.skipif(not RABBIT_URL, reason="TEST_RABBITMQ_URL not set")


# Integration tests use the dedicated smoke_checks queue set (infra/rabbitmq/definitions.json):
# ingestion_jobs has a real consumer (the brain worker) that would take the test messages.
IT_QUEUE = "smoke_checks"


@pytest.mark.integration
@needs_rabbit
async def test_publish_and_consume_roundtrip() -> None:
    import asyncio

    assert RABBIT_URL
    client = QueueClient(RABBIT_URL)
    await client.connect()
    got: asyncio.Future[MessageEnvelope] = asyncio.get_running_loop().create_future()

    async def handler(e: MessageEnvelope) -> None:
        if not got.done():
            got.set_result(e)

    env = MessageEnvelope.new("it.roundtrip", {"n": 1})
    tag = await client.consume(IT_QUEUE, handler)
    try:
        await client.publish(IT_QUEUE, env)
        received = await asyncio.wait_for(got, 10)
        assert received.id == env.id
        assert received.trace_id == env.trace_id
    finally:
        await client.close()
    assert tag


@pytest.mark.integration
@needs_rabbit
async def test_failing_handler_lands_in_dlq() -> None:
    import asyncio

    assert RABBIT_URL
    client = QueueClient(RABBIT_URL, max_retries=3)
    await client.connect()
    attempts: list[str] = []
    fourth = asyncio.Event()

    async def always_fail(e: MessageEnvelope) -> None:
        attempts.append(str(e.id))
        if len(attempts) >= 4:
            fourth.set()
        raise RuntimeError("boom")

    env = MessageEnvelope.new("it.dlq", {})
    await client.consume(IT_QUEUE, always_fail)
    await client.publish(IT_QUEUE, env)
    try:
        # retry TTLs are 1s + 3s + 9s = 13s in total
        async with asyncio.timeout(30):
            await fourth.wait()
            await asyncio.sleep(1)
        connection = await aio_pika.connect_robust(RABBIT_URL)
        async with connection:
            channel = await connection.channel()
            dlq = await channel.declare_queue(f"{IT_QUEUE}.dlq", passive=True)
            found = False
            for _ in range(20):
                incoming = await dlq.get(fail=False, timeout=2)
                if incoming is None:
                    break
                async with incoming.process():
                    if MessageEnvelope.model_validate_json(incoming.body).id == env.id:
                        found = True
            assert found
    finally:
        await client.close()
