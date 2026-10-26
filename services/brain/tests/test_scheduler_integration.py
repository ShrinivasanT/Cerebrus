"""Scheduler against a real Postgres: leader election, due jobs, push channels, pruning."""

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from brain_harness import (
    Harness,
    RecordingPublisher,
    build_drive_harness,
    env_urls,
    make_ref,
    text_content,
)
from sqlalchemy import text

from brain import pipeline
from brain.health import build_health_app, readiness_checks
from brain.scheduler import SchedulerLoop
from cb_common.jobs import JobType

pytestmark = pytest.mark.integration


def mine(recorder: RecordingPublisher, h: Harness) -> list[str]:
    return [e.type for e in recorder.history if e.payload.get("source_id") == str(h.source_id)]


def unique_key() -> str:
    # Never the real leader key: a scheduler may be running in the dev stack.
    return f"brain:test:leader:{uuid.uuid4().hex}"


async def test_only_the_leader_publishes(harness: Harness) -> None:
    key = unique_key()
    rec_a, rec_b = RecordingPublisher(), RecordingPublisher()
    a = SchedulerLoop(dataclasses.replace(harness.ctx, publisher=rec_a), lock_key=key)
    b = SchedulerLoop(dataclasses.replace(harness.ctx, publisher=rec_b), lock_key=key)
    try:
        assert await a.step() is True
        assert await b.step() is False
        assert mine(rec_a, harness) == [JobType.SOURCE_BACKFILL.value]  # new source, no state
        assert mine(rec_b, harness) == []

        # The leader remembers what it published: no spam while the worker catches up.
        await a.step()
        assert mine(rec_a, harness) == [JobType.SOURCE_BACKFILL.value]

        # When the leader goes away a follower takes over.
        await a.stop()
        assert await b.step() is True
        assert mine(rec_b, harness) == [JobType.SOURCE_BACKFILL.value]
    finally:
        await a.stop()
        await b.stop()


async def test_leader_notices_when_it_loses_its_connection(harness: Harness) -> None:
    loop = SchedulerLoop(
        dataclasses.replace(harness.ctx, publisher=RecordingPublisher()), lock_key=unique_key()
    )
    try:
        assert await loop.step() is True
        assert await loop.lock.still_held()
        await loop.lock.release()  # as if the connection had dropped
        assert not await loop.lock.still_held()
    finally:
        await loop.stop()


async def test_tick_publishes_what_is_due_and_only_that(harness: Harness) -> None:
    harness.connector.put(make_ref("d1"), text_content("hello"))  # something to back-fill
    await pipeline.backfill(harness.ctx, harness.source_id)
    rec = RecordingPublisher()
    loop = SchedulerLoop(dataclasses.replace(harness.ctx, publisher=rec), lock_key=unique_key())
    now = datetime.now(UTC)

    await loop.tick(now)  # just backfilled: nothing is due yet, except the first group sync
    assert mine(rec, harness) == [JobType.SOURCE_SYNC_GROUPS.value]

    later = now + timedelta(days=2)
    rec.clear()
    loop._enqueued.clear()  # a fresh process: only the database timestamps count
    await loop.tick(later)
    assert set(mine(rec, harness)) == {
        JobType.SOURCE_POLL_CHANGES.value,
        JobType.SOURCE_RECONCILE.value,
        JobType.SOURCE_SYNC_GROUPS.value,
    }


async def test_disabled_sources_get_no_jobs(harness: Harness) -> None:
    await harness.set_enabled(False)
    rec = RecordingPublisher()
    loop = SchedulerLoop(dataclasses.replace(harness.ctx, publisher=rec), lock_key=unique_key())
    await loop.tick(datetime.now(UTC))
    assert mine(rec, harness) == []


async def test_push_mode_creates_and_renews_watch_channels() -> None:
    if env_urls() is None:
        pytest.skip("TEST_* env not set")
    h = await build_drive_harness(
        drive_sync_trigger="push",
        event_receiver_public_url="https://hooks.example.test/",
        google_drive_webhook_token="webhook-secret",
    )
    try:
        await pipeline.backfill(h.ctx, h.source_id)
        loop = SchedulerLoop(h.ctx, lock_key=unique_key())
        now = datetime.now(UTC)

        async def channels() -> list[str]:
            async with h.session_factory() as session:
                rows = await session.execute(
                    text("SELECT channel_id FROM brain.drive_watch_channels WHERE source_id = :s"),
                    {"s": h.source_id},
                )
                return [r[0] for r in rows.all()]

        await loop.ensure_watch_channel(h.source_id, "google_drive", {}, "0", now)
        first = await channels()
        assert len(first) == 1 and first[0].startswith(f"cb-{h.source_id}-")

        await loop.ensure_watch_channel(h.source_id, "google_drive", {}, "0", now)  # still fresh
        assert await channels() == first

        # Fake channels live one hour; 50 minutes later it is time to renew.
        await loop.ensure_watch_channel(
            h.source_id, "google_drive", {}, "0", now + timedelta(minutes=50)
        )
        renewed = await channels()
        assert len(renewed) == 1 and renewed != first
    finally:
        await h.close()


async def test_push_mode_without_a_public_url_does_nothing() -> None:
    if env_urls() is None:
        pytest.skip("TEST_* env not set")
    h = await build_drive_harness(drive_sync_trigger="push", google_drive_webhook_token="tok")
    try:
        loop = SchedulerLoop(h.ctx, lock_key=unique_key())
        await loop.ensure_watch_channel(h.source_id, "google_drive", {}, "0", datetime.now(UTC))
        async with h.session_factory() as session:
            n = await session.scalar(
                text("SELECT count(*) FROM brain.drive_watch_channels WHERE source_id = :s"),
                {"s": h.source_id},
            )
        assert n == 0
    finally:
        await h.close()


async def test_old_webhook_receipts_are_pruned(harness: Harness) -> None:
    channel = f"it-{uuid.uuid4().hex}"
    now = datetime.now(UTC)
    async with harness.session_factory() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO brain.webhook_receipts (channel_id, message_number, received_at) "
                "VALUES (:c, 1, :old), (:c, 2, :new)"
            ),
            {"c": channel, "old": now - timedelta(days=8), "new": now - timedelta(days=1)},
        )
    try:
        loop = SchedulerLoop(harness.ctx, lock_key=unique_key())
        await loop.prune_receipts(now)
        async with harness.session_factory() as session:
            left = (
                (
                    await session.execute(
                        text(
                            "SELECT message_number FROM brain.webhook_receipts "
                            "WHERE channel_id = :c"
                        ),
                        {"c": channel},
                    )
                )
                .scalars()
                .all()
            )
        assert list(left) == [2]
        # Pruning runs at most hourly per process.
        assert loop._last_prune == now
    finally:
        async with harness.session_factory() as session, session.begin():
            await session.execute(
                text("DELETE FROM brain.webhook_receipts WHERE channel_id = :c"), {"c": channel}
            )


async def test_readiness_checks_db_and_queue(harness: Harness) -> None:
    app = build_health_app(readiness_checks(harness.settings, harness.engine, include_minio=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as client:
        ready = await client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"db": "ok", "queue": "ok"}
