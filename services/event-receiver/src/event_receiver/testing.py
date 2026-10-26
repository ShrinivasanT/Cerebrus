"""In-memory fakes for the receiver's publisher and receipt store, for tests."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from cb_common.queue import MessageEnvelope
from event_receiver.receipts import ReceiptTx

SECRET = "unit-test-secret"
SOURCE_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class FakePublisher:
    def __init__(self) -> None:
        self.published: list[MessageEnvelope] = []
        self.queues: list[str | None] = []
        self.fail = False

    async def publish(self, envelope: MessageEnvelope, queue: str | None = None) -> None:
        if self.fail:
            raise ConnectionError("broker down")
        self.published.append(envelope)
        self.queues.append(queue)

    async def close(self) -> None:
        return None


class FakeReceiptStore:
    """In-memory store with the same commit/rollback semantics as the Postgres one."""

    def __init__(self) -> None:
        self.committed: set[tuple[str, int]] = set()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[ReceiptTx]:
        pending: set[tuple[str, int]] = set()
        store = self

        class Tx:
            async def insert(self, channel_id: str, message_number: int) -> bool:
                key = (channel_id, message_number)
                if key in store.committed or key in pending:
                    return False
                pending.add(key)
                return True

        yield Tx()
        self.committed |= pending

    async def ping(self) -> None:
        return None

    async def close(self) -> None:
        return None
