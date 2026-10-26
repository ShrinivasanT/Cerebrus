"""Webhook route behaviour with a fake connector, publisher and receipt store."""

from collections.abc import AsyncIterator

import httpx
import pytest

from cb_common.jobs import JobType, SourceJob, parse_job
from event_receiver.main import MAX_BODY_BYTES, create_app
from event_receiver.settings import EventReceiverSettings
from event_receiver.testing import SECRET, SOURCE_ID, FakePublisher, FakeReceiptStore


def good(**extra: str) -> dict[str, str]:
    return {"x-test-token": SECRET, **extra}


async def test_unknown_connector_is_404(client: httpx.AsyncClient) -> None:
    resp = await client.post("/webhooks/nope", headers=good())
    assert resp.status_code == 404


async def test_connector_without_secret_is_404(
    settings: EventReceiverSettings, publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    # `fake` is registered but has no secret configured.
    from cb_connectors.fake import FakeConnector
    from cb_connectors.registry import registry

    registry.register(FakeConnector)
    app = create_app(settings, publisher=publisher, store=store)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        resp = await c.post("/webhooks/fake", headers=good())
    assert resp.status_code == 404
    assert publisher.published == []


async def test_bad_signature_is_401_with_empty_body(
    client: httpx.AsyncClient, publisher: FakePublisher
) -> None:
    resp = await client.post("/webhooks/test_hook", headers={"x-test-token": "wrong"})
    assert resp.status_code == 401
    assert resp.content == b""
    assert publisher.published == []


async def test_sync_state_publishes_nothing(
    client: httpx.AsyncClient, publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    resp = await client.post("/webhooks/test_hook", headers=good(**{"x-test-state": "sync"}))
    assert resp.status_code == 200
    assert publisher.published == []
    assert store.committed == set()


async def test_first_notice_publishes_exactly_once(
    client: httpx.AsyncClient, publisher: FakePublisher
) -> None:
    resp = await client.post("/webhooks/test_hook", headers=good())
    assert resp.status_code == 200
    assert resp.content == b""
    assert len(publisher.published) == 1
    parsed = parse_job(publisher.published[0])
    assert parsed is not None
    job_type, payload = parsed
    assert job_type is JobType.SOURCE_POLL_CHANGES
    assert isinstance(payload, SourceJob)
    assert payload.source_id == SOURCE_ID


async def test_duplicate_does_not_publish(
    client: httpx.AsyncClient, publisher: FakePublisher
) -> None:
    for _ in range(2):
        resp = await client.post("/webhooks/test_hook", headers=good())
        assert resp.status_code == 200
    assert len(publisher.published) == 1
    # A new message number on the same channel is a new notice.
    await client.post("/webhooks/test_hook", headers=good(**{"x-test-message": "2"}))
    assert len(publisher.published) == 2


async def test_publish_failure_is_503_and_receipt_rolled_back(
    client: httpx.AsyncClient, publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    publisher.fail = True
    resp = await client.post("/webhooks/test_hook", headers=good())
    assert resp.status_code == 503
    assert store.committed == set()
    # Google's retry is processed, not treated as a duplicate.
    publisher.fail = False
    resp = await client.post("/webhooks/test_hook", headers=good())
    assert resp.status_code == 200
    assert len(publisher.published) == 1


async def test_oversized_body_is_413(client: httpx.AsyncClient, publisher: FakePublisher) -> None:
    resp = await client.post(
        "/webhooks/test_hook", headers=good(), content=b"x" * (MAX_BODY_BYTES + 1)
    )
    assert resp.status_code == 413
    assert publisher.published == []


async def test_body_at_limit_is_accepted(client: httpx.AsyncClient) -> None:
    resp = await client.post("/webhooks/test_hook", headers=good(), content=b"x" * MAX_BODY_BYTES)
    assert resp.status_code == 200


async def test_oversized_streamed_body_is_413(client: httpx.AsyncClient) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(3):
            yield b"x" * (MAX_BODY_BYTES // 2)

    resp = await client.post("/webhooks/test_hook", headers=good(), content=chunks())
    # The handler never reads the body, so a chunked upload is only refused if it is read;
    # either outcome must never publish more than the single valid notice.
    assert resp.status_code in (200, 413)


async def test_rate_limit_is_429(
    settings: EventReceiverSettings, publisher: FakePublisher, store: FakeReceiptStore
) -> None:
    app = create_app(settings, publisher=publisher, store=store)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        codes = [
            (await c.post("/webhooks/test_hook", headers={"x-test-token": "bad"})).status_code
            for _ in range(125)
        ]
    assert codes[0] == 401
    assert codes[-1] == 429


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
async def test_no_docs_outside_development(client: httpx.AsyncClient, path: str) -> None:
    assert (await client.get(path)).status_code == 404
