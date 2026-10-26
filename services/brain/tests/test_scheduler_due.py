"""Pure scheduling decisions: what is due, and when a push channel must be renewed."""

from datetime import UTC, datetime, timedelta

from brain.scheduler import (
    BACKFILL_RETRY_SECONDS,
    GROUP_SYNC_MODES,
    PUSH_POLL_FACTOR,
    Intervals,
    SyncSnapshot,
    channel_needs_renewal,
    due_jobs,
)
from cb_common.jobs import JobType

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
INTERVALS = Intervals(
    poll=timedelta(seconds=60), reconcile=timedelta(hours=24), groups=timedelta(minutes=60)
)
B, P, R, G = (
    JobType.SOURCE_BACKFILL,
    JobType.SOURCE_POLL_CHANGES,
    JobType.SOURCE_RECONCILE,
    JobType.SOURCE_SYNC_GROUPS,
)


def ago(**kw: float) -> datetime:
    return NOW - timedelta(**kw)


def test_new_source_gets_only_a_backfill() -> None:
    assert due_jobs(SyncSnapshot(), NOW, INTERVALS, groups_supported=True) == [B]


def test_backfill_is_not_repeated_while_recently_requested() -> None:
    sent = {B: ago(seconds=BACKFILL_RETRY_SECONDS - 5)}
    assert due_jobs(SyncSnapshot(), NOW, INTERVALS, groups_supported=True, enqueued=sent) == []
    sent = {B: ago(seconds=BACKFILL_RETRY_SECONDS + 5)}
    assert due_jobs(SyncSnapshot(), NOW, INTERVALS, groups_supported=True, enqueued=sent) == [B]


def test_backfilled_source_waits_a_full_interval() -> None:
    snap = SyncSnapshot(cursor="1", last_backfill_at=ago(seconds=5))
    assert due_jobs(snap, NOW, INTERVALS, groups_supported=False) == []


def test_poll_due_after_interval() -> None:
    snap = SyncSnapshot(
        cursor="1",
        last_backfill_at=ago(hours=1),
        last_poll_at=ago(seconds=61),
        last_reconcile_at=ago(hours=1),
    )
    assert due_jobs(snap, NOW, INTERVALS, groups_supported=False) == [P]
    fresh = SyncSnapshot(
        cursor="1",
        last_backfill_at=ago(hours=1),
        last_poll_at=ago(seconds=30),
        last_reconcile_at=ago(hours=1),
    )
    assert due_jobs(fresh, NOW, INTERVALS, groups_supported=False) == []


def test_recent_publication_suppresses_a_repeat() -> None:
    snap = SyncSnapshot(cursor="1", last_backfill_at=ago(hours=1), last_poll_at=ago(minutes=5))
    sent = {P: ago(seconds=2)}
    assert P not in due_jobs(snap, NOW, INTERVALS, groups_supported=False, enqueued=sent)


def test_reconcile_and_groups_follow_their_own_intervals() -> None:
    snap = SyncSnapshot(
        cursor="1",
        last_backfill_at=ago(days=3),
        last_poll_at=ago(seconds=1),
        last_reconcile_at=ago(hours=25),
        last_group_sync_at=ago(minutes=61),
    )
    assert due_jobs(snap, NOW, INTERVALS, groups_supported=True) == [R, G]
    assert due_jobs(snap, NOW, INTERVALS, groups_supported=False) == [R]


def test_first_reconcile_is_measured_from_the_backfill() -> None:
    snap = SyncSnapshot(cursor="1", last_backfill_at=ago(hours=23), last_poll_at=ago(seconds=1))
    assert R not in due_jobs(snap, NOW, INTERVALS, groups_supported=False)
    snap = SyncSnapshot(cursor="1", last_backfill_at=ago(hours=25), last_poll_at=ago(seconds=1))
    assert R in due_jobs(snap, NOW, INTERVALS, groups_supported=False)


def test_first_group_sync_is_due_immediately() -> None:
    snap = SyncSnapshot(cursor="1", last_backfill_at=ago(seconds=1), last_poll_at=ago(seconds=1))
    assert due_jobs(snap, NOW, INTERVALS, groups_supported=True) == [G]


def test_push_mode_polls_at_a_tenth_of_the_rate() -> None:
    push = Intervals(
        poll=INTERVALS.poll, reconcile=INTERVALS.reconcile, groups=INTERVALS.groups, push=True
    )
    base = {"cursor": "1", "last_backfill_at": ago(hours=1), "last_reconcile_at": ago(hours=1)}
    just_over = SyncSnapshot(**base, last_poll_at=ago(seconds=61))  # type: ignore[arg-type]
    assert due_jobs(just_over, NOW, push, groups_supported=False) == []
    overdue = SyncSnapshot(
        **base,  # type: ignore[arg-type]
        last_poll_at=ago(seconds=60 * PUSH_POLL_FACTOR + 1),
    )
    assert due_jobs(overdue, NOW, push, groups_supported=False) == [P]


def test_channel_renewal_window() -> None:
    created = NOW - timedelta(hours=10)
    expires = NOW + timedelta(hours=14)  # 24h lifetime, 14h left
    assert not channel_needs_renewal(created, expires, NOW)
    assert channel_needs_renewal(created, expires, expires - timedelta(hours=5))  # < 25% left
    assert channel_needs_renewal(created, expires, expires + timedelta(minutes=1))  # expired
    assert channel_needs_renewal(NOW, NOW, NOW)  # degenerate lifetime


def test_group_sync_modes_allow_service_account_and_fake_but_not_oauth() -> None:
    assert "service_account" in GROUP_SYNC_MODES
    assert "fake" in GROUP_SYNC_MODES
    assert "oauth" not in GROUP_SYNC_MODES
