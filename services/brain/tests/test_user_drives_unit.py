"""Phase 7 users' own Drives: the fake persona slice and per-user scheduling (no database)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from brain.scheduler import Intervals, user_drive_jobs
from brain.user_drives import PersonaDriveClient
from cb_common.jobs import JobType
from cb_common.models import UserDriveCursor
from cb_connectors.google_drive import DriveNotFoundError, FakeDriveClient

MANIFEST = Path(__file__).resolve().parents[3] / "infra" / "demo" / "drive" / "manifest.json"


@pytest.fixture
def drive() -> FakeDriveClient:
    return FakeDriveClient(MANIFEST)


async def test_persona_sees_only_files_shared_with_them_directly(drive: FakeDriveClient) -> None:
    alice = PersonaDriveClient(drive, "Alice@demo.test")
    ids = [f["id"] async for f in alice.iter_files()]
    # Shared with alice by name; group, domain and link shares are not "her" files.
    assert ids == ["slides_q3_roadmap"]
    assert await alice.crawler_identity() == "alice@demo.test"
    assert await alice.get_file("doc_robot_arm") is None
    with pytest.raises(DriveNotFoundError):
        await alice.list_permissions("sheet_salary_bands")
    cfo = PersonaDriveClient(drive, "cfo@demo.test")
    assert [f["id"] async for f in cfo.iter_files()] == ["sheet_salary_bands"]


async def test_persona_changes_turn_lost_access_into_removals(drive: FakeDriveClient) -> None:
    alice = PersonaDriveClient(drive, "alice@demo.test")
    token = await alice.get_start_page_token()
    drive.unshare("slides_q3_roadmap", "alice@demo.test", "user")
    drive.edit("doc_robot_arm", b"new text")
    page = await alice.list_changes(token)
    assert {(c["fileId"], c["removed"]) for c in page.changes} == {
        ("slides_q3_roadmap", True),
        ("doc_robot_arm", True),
    }


def _cursor(**values: object) -> UserDriveCursor:
    return UserDriveCursor(user_id=uuid.uuid4(), **values)


INTERVALS = Intervals(
    poll=timedelta(seconds=60), reconcile=timedelta(hours=24), groups=timedelta(1)
)
NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)


def test_new_user_without_cursor_gets_a_backfill_only() -> None:
    assert user_drive_jobs(_cursor(), NOW, INTERVALS) == [JobType.USER_DRIVE_BACKFILL]
    recent = {JobType.USER_DRIVE_BACKFILL: NOW - timedelta(seconds=30)}
    assert user_drive_jobs(_cursor(), NOW, INTERVALS, recent) == []


def test_connected_user_is_polled_and_reconciled() -> None:
    cursor = _cursor(
        page_token="5",
        last_backfill_at=NOW - timedelta(days=2),
        last_poll_at=NOW - timedelta(minutes=5),
    )
    assert user_drive_jobs(cursor, NOW, INTERVALS) == [
        JobType.USER_DRIVE_POLL,
        JobType.USER_DRIVE_RECONCILE,
    ]
    fresh = _cursor(page_token="5", last_backfill_at=NOW, last_poll_at=NOW)
    assert user_drive_jobs(fresh, NOW, INTERVALS) == []
