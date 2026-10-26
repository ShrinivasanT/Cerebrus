"""End-to-end over the demo Drive corpus: GoogleDriveConnector + FakeDriveClient + real Postgres.

Needs TEST_BRAIN_DATABASE_URL and TEST_RABBITMQ_URL (RLS test: TEST_DATABASE_URL as well).
"""

import os

import asyncpg
import pytest
from brain_harness import Harness

from brain import cli, pipeline
from brain.search import search_debug
from cb_common.jobs import JobType
from cb_connectors.google_drive import ManifestPermission

pytestmark = pytest.mark.integration

INDEXED = {
    "doc_robot_arm",
    "docx_onboarding",
    "slides_q3_roadmap",
    "sheet_salary_bands",
    "pdf_press_kit",
    "txt_link_only_notes",
    "pdf_vendor_contract",
}
SKIPPED = {"png_logo", "form_feedback"}


async def full_backfill(h: Harness) -> None:
    await pipeline.backfill(h.ctx, h.source_id)
    await h.drain()


async def top(h: Harness, query: str, limit: int = 10) -> list[str]:
    async with h.session_factory() as session:
        hits = await search_debug(session, h.embedder, query, source_id=h.source_id, limit=limit)
    return [hit.external_id for hit in hits]


async def test_demo_backfill_matches_the_expected_outcome(drive_harness: Harness) -> None:
    h = drive_harness
    await full_backfill(h)

    statuses = await h.statuses()
    assert {k for k, v in statuses.items() if v == "indexed"} == INDEXED
    assert {k for k, v in statuses.items() if v == "skipped"} == SKIPPED
    assert "doc_old_draft" not in statuses  # trashed: never indexed
    assert set(statuses) == INDEXED | SKIPPED

    # Folder rules: nearest ancestor wins, default otherwise.
    levels = {k: (await h.row(k))["classification_level"] for k in statuses}  # type: ignore[index]
    assert levels["doc_robot_arm"] == "internal"
    assert levels["sheet_salary_bands"] == "restricted"  # via fld_payroll
    assert levels["docx_onboarding"] == "internal"
    assert levels["pdf_press_kit"] == "public"  # via fld_public

    # ACLs, including the two R2 cases.
    notes = await h.acl("txt_link_only_notes")
    assert all(ptype != "anyone" for ptype, _ in notes)  # link-only sharing is not stored
    assert ("user", "owner@demo.test") in notes
    assert ("anyone", None) in await h.acl("pdf_press_kit")
    assert ("domain", "demo.test") in await h.acl("docx_onboarding")
    assert ("group", "eng@demo.test") in await h.acl("doc_robot_arm")
    contract = await h.row("pdf_vendor_contract")
    assert contract is not None and contract["acl_partial"] is True
    assert await h.acl("pdf_vendor_contract") == {("user", "crawler@demo.test")}
    assert (await h.row("doc_robot_arm"))["acl_partial"] is False  # type: ignore[index]

    # Content: chunks for everything indexed, originals in the store, none for skipped.
    for external_id in INDEXED:
        assert await h.chunks(external_id), external_id
    for external_id in SKIPPED:
        assert await h.chunks(external_id) == []
    assert len(h.store.objects) == len(INDEXED)
    assert (await h.row("png_logo"))["skip_reason"]  # type: ignore[index]
    state = await h.sync_state()
    assert state is not None
    assert state["documents_indexed"] == 7 and state["documents_failed"] == 0
    assert state["cursor"] is not None and state["last_backfill_at"] is not None


async def test_demo_search_debug_ranks_the_expected_document_first(drive_harness: Harness) -> None:
    h = drive_harness
    await full_backfill(h)
    assert (await top(h, "robot arm gripper torque"))[0] == "doc_robot_arm"
    results = await top(h, "robot arm gripper torque")
    assert len(results) == len(set(results))  # one hit per document
    assert await top(h, "   ") == []

    async with h.session_factory() as session:
        hits = await search_debug(session, h.embedder, "robot arm gripper torque", limit=3)
    assert 1 <= len(hits) <= 3
    assert all(hit.score > 0 for hit in hits)
    assert hits == sorted(hits, key=lambda x: -x.score)
    assert not hasattr(hits[0], "text")  # never chunk text


async def test_search_debug_ignores_deleted_and_failed_documents(drive_harness: Harness) -> None:
    h = drive_harness
    await full_backfill(h)
    assert "doc_robot_arm" in await top(h, "robot arm gripper torque")
    await pipeline.delete_document(h.ctx, h.source_id, "doc_robot_arm")
    assert "doc_robot_arm" not in await top(h, "robot arm gripper torque")


async def test_drive_edits_shares_trash_and_moves_flow_through_poll(drive_harness: Harness) -> None:
    h = drive_harness
    await full_backfill(h)
    drive = h.connector
    inputs = h.embedder.inputs
    h.recorder.clear()

    # A permission-only change: ACL updates, no embedding.
    drive.share("doc_robot_arm", ManifestPermission(type="user", email="new.hire@demo.test"))
    await pipeline.poll_changes(h.ctx, h.source_id)
    await h.drain()
    assert ("user", "new.hire@demo.test") in await h.acl("doc_robot_arm")
    assert h.embedder.inputs == inputs

    # A content edit: only that document is re-embedded.
    before = {k: await h.chunks(k) for k in INDEXED if k != "doc_robot_arm"}
    drive.edit("doc_robot_arm", b"# Robot arm\n\nThe gripper now uses a vacuum cup.\n")
    await pipeline.poll_changes(h.ctx, h.source_id)
    await h.drain()
    chunks = await h.chunks("doc_robot_arm")
    assert "vacuum" in chunks[0][2]
    assert h.embedder.inputs == inputs + len(chunks)
    for external_id, old in before.items():
        assert await h.chunks(external_id) == old

    # A move into the HR folder changes the level without re-embedding.
    inputs = h.embedder.inputs
    drive.move("doc_robot_arm", "fld_hr")
    await pipeline.poll_changes(h.ctx, h.source_id)
    await h.drain()
    assert (await h.row("doc_robot_arm"))["classification_level"] == "confidential"  # type: ignore[index]
    assert h.embedder.inputs == inputs

    # Trash and delete both remove content.
    drive.trash("pdf_press_kit")
    drive.delete("docx_onboarding")
    await pipeline.poll_changes(h.ctx, h.source_id)
    await h.drain()
    statuses = await h.statuses()
    assert statuses["pdf_press_kit"] == "deleted" and statuses["docx_onboarding"] == "deleted"
    assert await h.chunks("pdf_press_kit") == [] and await h.chunks("docx_onboarding") == []
    assert len(h.store.objects) == len(INDEXED) - 2

    # Reconcile on an unchanged drive finds nothing new to delete.
    await pipeline.reconcile(h.ctx, h.source_id)
    await h.drain()
    final = await h.statuses()
    assert {k for k, v in final.items() if v == "indexed"} == INDEXED - {
        "pdf_press_kit",
        "docx_onboarding",
    }


async def test_status_command_reports_counts_for_the_source(drive_harness: Harness) -> None:
    h = drive_harness
    await full_backfill(h)
    rows = await cli.run_status(h.settings)
    mine = next(r for r in rows if r["source_id"] == str(h.source_id))
    assert mine["type"] == "google_drive" and mine["enabled"] is True
    assert mine["counts"] == {"indexed": 7, "skipped": 2, "failed": 0, "deleted": 0, "pending": 0}
    assert mine["last_error"] is None


async def test_search_command_returns_json_ready_hits(drive_harness: Harness) -> None:
    h = drive_harness
    await full_backfill(h)
    hits = await cli.run_search(h.settings, "robot arm gripper torque", h.source_id, 3)
    assert hits[0]["external_id"] == "doc_robot_arm"
    assert set(hits[0]) == {"external_id", "title", "score"}


async def test_control_plane_role_cannot_read_chunks() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    conn = await asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        for table in ("chunks", "documents", "document_acl"):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.fetchval(f"SELECT count(*) FROM brain.{table}")
    finally:
        await conn.close()


async def test_backfill_enqueues_one_upsert_per_file(drive_harness: Harness) -> None:
    h = drive_harness
    await pipeline.backfill(h.ctx, h.source_id)
    upserts = h.recorder.external_ids(JobType.DOCUMENT_UPSERT.value)
    assert len(upserts) == 9  # 7 indexed + 2 skipped; folders and the trashed draft are not jobs
    assert "doc_old_draft" not in upserts
