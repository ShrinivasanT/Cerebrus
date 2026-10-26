"""PostgresReceiptStore against a real database (needs ``TEST_EVENT_RECEIVER_DATABASE_URL``,
a URL for a role that can insert into ``brain.webhook_receipts``)."""

import os
import uuid
from collections.abc import AsyncIterator

import pytest

from event_receiver.receipts import PostgresReceiptStore

pytestmark = pytest.mark.integration


@pytest.fixture
async def pg_store() -> AsyncIterator[PostgresReceiptStore]:
    url = os.environ.get("TEST_EVENT_RECEIVER_DATABASE_URL")
    if not url:
        pytest.skip("TEST_EVENT_RECEIVER_DATABASE_URL not set")
    store = PostgresReceiptStore(url)
    yield store
    await store.close()


async def test_dedupe(pg_store: PostgresReceiptStore) -> None:
    channel = f"cb-test-{uuid.uuid4().hex}"
    async with pg_store.transaction() as tx:
        assert await tx.insert(channel, 1) is True
    async with pg_store.transaction() as tx:
        assert await tx.insert(channel, 1) is False
        assert await tx.insert(channel, 2) is True


async def test_rollback_on_error(pg_store: PostgresReceiptStore) -> None:
    channel = f"cb-test-{uuid.uuid4().hex}"
    with pytest.raises(RuntimeError):
        async with pg_store.transaction() as tx:
            assert await tx.insert(channel, 1) is True
            raise RuntimeError("publish failed")
    async with pg_store.transaction() as tx:
        assert await tx.insert(channel, 1) is True
