"""The scheduler: decides which periodic jobs are due and publishes them.

Run with ``python -m brain.scheduler``. Only one scheduler leads at a time: leadership is a
Postgres advisory lock held on a dedicated connection, retried every few seconds by followers,
so it is safe to start the service twice.

What runs when is computed from ``brain.source_sync_state`` timestamps (so a restart does not
re-publish everything) plus a small in-memory memory of what this process just published (so a
slow worker does not make us publish the same job on every tick). ``due_jobs`` is pure.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, text

from brain.db import LEADER_LOCK_KEY, AdvisoryLock, leader_lock
from brain.health import build_health_app, make_health_server, readiness_checks
from brain.pipeline import PipelineContext, SourceInfo
from brain.runtime import build_runtime
from brain.settings import BrainSettings, load_brain_settings
from brain.worker import install_stop_handlers
from cb_common.jobs import JobType, SourceJob, UserDriveJob, job_envelope
from cb_common.logging import configure_logging, get_logger
from cb_common.models import DriveWatchChannel, Source, SourceSyncState, UserDriveCursor
from cb_connectors.google_drive import GoogleDriveConnector, channel_token, new_channel_id

SERVICE = "brain-scheduler"
log = get_logger(__name__)

# Do not ask for a first backfill more often than this (it can take a while).
BACKFILL_RETRY_SECONDS = 300.0
# In push mode, polling stays on as a safety net at this multiple of the poll interval.
PUSH_POLL_FACTOR = 10
# A channel is renewed once less than this fraction of its lifetime is left.
CHANNEL_RENEW_FRACTION = 0.25
RECEIPT_RETENTION = timedelta(days=7)
PRUNE_EVERY = timedelta(hours=1)
MAX_TICK_SECONDS = 5.0
# google_drive modes with a group directory (the fake client serves the demo manifest groups).
GROUP_SYNC_MODES = frozenset({"service_account", "fake"})


@dataclass(frozen=True)
class SyncSnapshot:
    """The timestamps ``due_jobs`` needs from ``source_sync_state``."""

    cursor: str | None = None
    last_backfill_at: datetime | None = None
    last_poll_at: datetime | None = None
    last_reconcile_at: datetime | None = None
    last_group_sync_at: datetime | None = None


@dataclass(frozen=True)
class Intervals:
    poll: timedelta
    reconcile: timedelta
    groups: timedelta
    push: bool = False


def _latest(*values: datetime | None) -> datetime | None:
    present = [v for v in values if v is not None]
    return max(present) if present else None


def _elapsed(since: datetime | None, now: datetime, interval: timedelta) -> bool:
    return since is None or now - since >= interval


def due_jobs(
    snapshot: SyncSnapshot,
    now: datetime,
    intervals: Intervals,
    *,
    groups_supported: bool,
    enqueued: Mapping[JobType, datetime] | None = None,
) -> list[JobType]:
    """Which source-level jobs should be published now.

    ``enqueued`` holds what this process published recently (not yet reflected in the sync
    state). A source with neither a cursor nor a backfill gets only a backfill.
    """
    sent = enqueued or {}
    if snapshot.cursor is None and snapshot.last_backfill_at is None:
        if _elapsed(
            sent.get(JobType.SOURCE_BACKFILL), now, timedelta(seconds=BACKFILL_RETRY_SECONDS)
        ):
            return [JobType.SOURCE_BACKFILL]
        return []

    due: list[JobType] = []
    poll_every = intervals.poll * (PUSH_POLL_FACTOR if intervals.push else 1)
    poll_since = _latest(
        snapshot.last_poll_at, snapshot.last_backfill_at, sent.get(JobType.SOURCE_POLL_CHANGES)
    )
    if _elapsed(poll_since, now, poll_every):
        due.append(JobType.SOURCE_POLL_CHANGES)

    # The backfill just listed everything, so the first reconcile is a full interval later.
    reconcile_since = _latest(
        snapshot.last_reconcile_at, snapshot.last_backfill_at, sent.get(JobType.SOURCE_RECONCILE)
    )
    if _elapsed(reconcile_since, now, intervals.reconcile):
        due.append(JobType.SOURCE_RECONCILE)

    if groups_supported:
        group_since = _latest(snapshot.last_group_sync_at, sent.get(JobType.SOURCE_SYNC_GROUPS))
        if _elapsed(group_since, now, intervals.groups):
            due.append(JobType.SOURCE_SYNC_GROUPS)
    return due


# Users' own Drives (Phase 7): source-level jobs become the same job for one connected user.
USER_DRIVE_JOBS: dict[JobType, JobType] = {
    JobType.SOURCE_BACKFILL: JobType.USER_DRIVE_BACKFILL,
    JobType.SOURCE_POLL_CHANGES: JobType.USER_DRIVE_POLL,
    JobType.SOURCE_RECONCILE: JobType.USER_DRIVE_RECONCILE,
}
USER_DRIVES_TYPE = "google_drive_users"


def user_drive_jobs(
    cursor: UserDriveCursor,
    now: datetime,
    intervals: Intervals,
    enqueued: Mapping[JobType, datetime] | None = None,
) -> list[JobType]:
    """Due per-user jobs for one connected user (no push channels and no group sync)."""
    snapshot = SyncSnapshot(
        cursor=cursor.page_token,
        last_backfill_at=cursor.last_backfill_at,
        last_poll_at=cursor.last_poll_at,
        last_reconcile_at=cursor.last_reconcile_at,
    )
    sent = {
        src: enqueued[dst] for src, dst in USER_DRIVE_JOBS.items() if enqueued and dst in enqueued
    }
    plain = Intervals(poll=intervals.poll, reconcile=intervals.reconcile, groups=intervals.groups)
    return [
        USER_DRIVE_JOBS[j]
        for j in due_jobs(snapshot, now, plain, groups_supported=False, enqueued=sent)
        if j in USER_DRIVE_JOBS
    ]


def channel_needs_renewal(created_at: datetime, expires_at: datetime, now: datetime) -> bool:
    """True once a push channel is expired or in the last quarter of its lifetime."""
    lifetime = expires_at - created_at
    if lifetime <= timedelta(0):
        return True
    return expires_at - now < lifetime * CHANNEL_RENEW_FRACTION


def intervals_from(settings: BrainSettings) -> Intervals:
    return Intervals(
        poll=timedelta(seconds=settings.drive_poll_interval_seconds),
        reconcile=timedelta(hours=settings.reconcile_interval_hours),
        groups=timedelta(minutes=settings.group_sync_interval_minutes),
        push=settings.drive_sync_trigger == "push",
    )


def tick_seconds(settings: BrainSettings) -> float:
    return max(1.0, min(MAX_TICK_SECONDS, settings.drive_poll_interval_seconds / 2))


@dataclass
class SchedulerLoop:
    """One scheduler instance: leader election plus the periodic tick."""

    ctx: PipelineContext
    lock_key: str = LEADER_LOCK_KEY
    lock: AdvisoryLock = field(init=False)
    leading: bool = field(default=False, init=False)
    _enqueued: dict[uuid.UUID, dict[JobType, datetime]] = field(default_factory=dict, init=False)
    _user_enqueued: dict[uuid.UUID, dict[JobType, datetime]] = field(
        default_factory=dict, init=False
    )
    _last_prune: datetime | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.lock = leader_lock(self.ctx.engine, self.lock_key)

    async def step(self, now: datetime | None = None) -> bool:
        """Acquire or keep leadership and, if leading, run one tick. Returns whether it led."""
        if self.leading and not await self.lock.still_held():
            log.warning("scheduler_leadership_lost")
            self.leading = False
        if not self.leading:
            self.leading = await self.lock.try_acquire()
            if self.leading:
                log.info("scheduler_became_leader")
        if not self.leading:
            return False
        try:
            await self.tick(now or datetime.now(UTC))
        except Exception as exc:
            log.error("scheduler_tick_failed", error_type=type(exc).__name__)
        return True

    async def stop(self) -> None:
        self.leading = False
        await self.lock.release()

    async def tick(self, now: datetime) -> None:
        settings = self.ctx.settings
        intervals = intervals_from(settings)
        async with self.ctx.session_factory() as session:
            rows = (
                await session.execute(
                    select(Source, SourceSyncState)
                    .outerjoin(SourceSyncState, SourceSyncState.source_id == Source.id)
                    .where(Source.enabled.is_(True))
                    .order_by(Source.created_at)
                )
            ).all()
        for source, state in rows:
            if source.type == USER_DRIVES_TYPE:
                await self.tick_user_drives(now, intervals)
                continue
            snapshot = SyncSnapshot(
                cursor=state.cursor if state else None,
                last_backfill_at=state.last_backfill_at if state else None,
                last_poll_at=state.last_poll_at if state else None,
                last_reconcile_at=state.last_reconcile_at if state else None,
                last_group_sync_at=state.last_group_sync_at if state else None,
            )
            # Without Workspace credentials a group sync would be a no-op; do not publish it.
            # The fake client serves the demo manifest's groups, so it is allowed too.
            groups_supported = not (
                source.type == "google_drive"
                and self.ctx.effective_drive_mode not in GROUP_SYNC_MODES
            )
            sent = self._enqueued.setdefault(source.id, {})
            for job_type in due_jobs(
                snapshot, now, intervals, groups_supported=groups_supported, enqueued=sent
            ):
                await self.ctx.publisher.publish(
                    job_envelope(job_type, SourceJob(source_id=source.id))
                )
                sent[job_type] = now
                log.info("scheduled_job", source_id=str(source.id), job_type=job_type.value)
            if source.type == "google_drive" and snapshot.cursor is not None:
                await self.ensure_watch_channel(
                    source.id, source.type, source.config, snapshot.cursor, now
                )
        await self.prune_receipts(now)

    async def tick_user_drives(self, now: datetime, intervals: Intervals) -> None:
        """Poll and reconcile each connected user's own Drive (``brain.user_drive_cursors``)."""
        async with self.ctx.session_factory() as session:
            cursors = list(await session.scalars(select(UserDriveCursor)))
        live = {c.user_id for c in cursors}
        for gone in set(self._user_enqueued) - live:
            del self._user_enqueued[gone]
        for cursor in cursors:
            sent = self._user_enqueued.setdefault(cursor.user_id, {})
            for job_type in user_drive_jobs(cursor, now, intervals, sent):
                await self.ctx.publisher.publish(
                    job_envelope(job_type, UserDriveJob(user_id=cursor.user_id))
                )
                sent[job_type] = now
                log.info("scheduled_user_drive_job", job_type=job_type.value)

    # --- push mode --------------------------------------------------------------------------

    async def ensure_watch_channel(
        self,
        source_id: uuid.UUID,
        source_type: str,
        config: Mapping[str, object],
        cursor: str,
        now: datetime,
    ) -> None:
        """Keep one live Drive push channel per source (push mode only); never raises."""
        settings = self.ctx.settings
        if settings.drive_sync_trigger != "push":
            return
        secret = settings.google_drive_webhook_token
        base = settings.event_receiver_public_url
        if secret is None or not base:
            log.warning("push_mode_missing_config", source_id=str(source_id))
            return
        try:
            async with self.ctx.session_factory() as session:
                channels = list(
                    (
                        await session.execute(
                            select(DriveWatchChannel).where(
                                DriveWatchChannel.source_id == source_id
                            )
                        )
                    ).scalars()
                )
            if any(not channel_needs_renewal(c.created_at, c.expires_at, now) for c in channels):
                return
            connector = self.ctx.resolve_connector(
                SourceInfo(id=source_id, type=source_type, name="", config=dict(config))
            )
            if not isinstance(connector, GoogleDriveConnector):
                return
            channel_id = new_channel_id(source_id)
            address = f"{base.rstrip('/')}/webhooks/google_drive"
            resource_id, expires_at = await connector.watch(
                cursor, channel_id, channel_token(secret.get_secret_value(), channel_id), address
            )
            async with self.ctx.session_factory() as session, session.begin():
                session.add(
                    DriveWatchChannel(
                        channel_id=channel_id,
                        source_id=source_id,
                        resource_id=resource_id,
                        expires_at=expires_at,
                        created_at=now,
                    )
                )
            log.info("watch_channel_created", source_id=str(source_id))
            # The old channels are redundant now; stopping them is best effort.
            for old in channels:
                try:
                    await connector.stop_watch(old.channel_id, old.resource_id)
                except Exception as exc:
                    log.warning("watch_channel_stop_failed", error_type=type(exc).__name__)
                async with self.ctx.session_factory() as session, session.begin():
                    await session.execute(
                        delete(DriveWatchChannel).where(
                            DriveWatchChannel.channel_id == old.channel_id
                        )
                    )
        except Exception as exc:
            # Polling continues as the safety net.
            log.error(
                "watch_channel_failed", source_id=str(source_id), error_type=type(exc).__name__
            )

    async def prune_receipts(self, now: datetime) -> None:
        if self._last_prune is not None and now - self._last_prune < PRUNE_EVERY:
            return
        self._last_prune = now
        async with self.ctx.session_factory() as session, session.begin():
            result = await session.execute(
                text("DELETE FROM brain.webhook_receipts WHERE received_at < :cutoff"),
                {"cutoff": now - RECEIPT_RETENTION},
            )
        removed = int(getattr(result, "rowcount", 0) or 0)
        if removed:
            log.info("webhook_receipts_pruned", count=removed)


async def run(settings: BrainSettings, stop: asyncio.Event | None = None) -> None:
    stop = stop or asyncio.Event()
    runtime = await build_runtime(settings, service=SERVICE)
    await runtime.start_config()
    loop = SchedulerLoop(runtime.ctx)
    # The scheduler never touches MinIO, so readiness does not depend on it.
    health = make_health_server(
        build_health_app(readiness_checks(settings, runtime.engine, include_minio=False))
    )
    health_task = asyncio.create_task(health.serve(), name="health")
    pause = tick_seconds(settings)
    log.info("scheduler_started", tick_seconds=pause)
    try:
        while not stop.is_set():
            await loop.step()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), pause)
    finally:
        await loop.stop()
        health.should_exit = True
        await asyncio.gather(health_task, return_exceptions=True)
        await runtime.aclose()
    log.info("scheduler_stopped")


def main() -> None:
    settings = load_brain_settings()
    configure_logging(SERVICE, settings.log_level)

    async def runner() -> None:
        stop = asyncio.Event()
        install_stop_handlers(stop)
        await run(settings, stop)

    asyncio.run(runner())


if __name__ == "__main__":
    main()
