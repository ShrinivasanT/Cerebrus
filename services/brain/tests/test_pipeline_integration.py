"""Pipeline behaviour against a real Postgres, with a fake connector, embedder and store.

Needs TEST_BRAIN_DATABASE_URL and TEST_RABBITMQ_URL (see scripts/test_env.sh). Every test owns a
uniquely named source and removes everything it created.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from brain_harness import (
    Harness,
    RecordingSpans,
    acl_of,
    build_harness,
    env_urls,
    make_ref,
    make_settings,
    text_content,
)
from sqlalchemy import text

from brain import pipeline
from brain.db import source_lock
from brain.embedding import EmbeddingError
from brain.extraction import ExtractedEntity, ExtractionResult, FakeExtractor
from brain.storage import object_key
from cb_common.jobs import JobType
from cb_connectors import DocumentRef, GroupMembership
from cb_connectors.fake import FakeConnector

pytestmark = pytest.mark.integration

LONG_BODY = "\n\n".join(
    f"Paragraph {i} describes subsystem {i} of the gripper. " + "It holds torque. " * 40
    for i in range(14)
)


def seed(
    h: Harness,
    external_id: str,
    body: str = "The robot arm gripper torque limit is 12 Nm.",
    *,
    version: str = "1",
    parents: tuple[str, ...] = (),
    acl: Any = None,
    mime_type: str = "text/plain",
) -> DocumentRef:
    ref = make_ref(external_id, version=version, parents=parents, mime_type=mime_type)
    h.connector.put(ref, text_content(body, mime_type), acl or acl_of(("user", "a@demo.test")))
    return ref


async def upsert(h: Harness, ref: DocumentRef | str, *, snapshot: bool = True) -> None:
    external_id = ref if isinstance(ref, str) else ref.external_id
    payload = ref.model_dump(mode="json") if isinstance(ref, DocumentRef) and snapshot else None
    await pipeline.upsert_document(h.ctx, h.source_id, external_id, payload)


def fetches(h: Harness) -> int:
    return sum(1 for name, _ in h.connector.calls if name == "fetch")


# --- indexing -----------------------------------------------------------------------------------


async def test_new_document_is_indexed_with_acl_level_and_object(harness: Harness) -> None:
    ref = seed(
        harness,
        "d1",
        acl=acl_of(("user", "a@demo.test"), ("group", "eng@demo.test"), ("domain", "demo.test")),
    )
    await upsert(harness, ref)

    row = await harness.row("d1")
    assert row is not None
    assert row["status"] == "indexed"
    assert row["classification_level"] == "internal"
    assert row["acl_partial"] is False
    assert row["acl_synced_at"] is not None and row["indexed_at"] is not None
    assert row["deleted_at"] is None
    chunks = await harness.chunks("d1")
    assert len(chunks) >= 1
    assert "gripper" in chunks[0][2]
    assert await harness.acl("d1") == {
        ("user", "a@demo.test"),
        ("group", "eng@demo.test"),
        ("domain", "demo.test"),
    }
    key = object_key(harness.source_id, "d1", row["content_hash"])
    assert row["minio_key"] == key
    assert key in harness.store.objects
    state = await harness.sync_state()
    assert state is not None and state["documents_indexed"] == 1


async def test_upsert_without_snapshot_asks_the_source(harness: Harness) -> None:
    seed(harness, "d1")
    await upsert(harness, "d1", snapshot=False)
    assert ("get_document", "d1") in harness.connector.calls
    assert (await harness.row("d1"))["status"] == "indexed"  # type: ignore[index]


async def test_upsert_of_a_vanished_document_is_a_delete(harness: Harness) -> None:
    seed(harness, "d1")
    await upsert(harness, "d1")
    harness.connector.remove("d1")
    await upsert(harness, "d1", snapshot=False)
    assert (await harness.row("d1"))["status"] == "deleted"  # type: ignore[index]


async def test_unchanged_version_means_zero_fetches_and_zero_embeddings(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await upsert(harness, ref)
    first = await harness.row("d1")
    fetched, embedded, calls = fetches(harness), harness.embedder.inputs, harness.embedder.calls

    await upsert(harness, ref)

    assert fetches(harness) == fetched
    assert harness.embedder.inputs == embedded and harness.embedder.calls == calls
    again = await harness.row("d1")
    assert again is not None and first is not None
    assert again["acl_synced_at"] > first["acl_synced_at"]  # metadata and ACL were refreshed
    assert again["content_hash"] == first["content_hash"]


async def test_permission_only_change_updates_acl_with_zero_embeddings(harness: Harness) -> None:
    ref = seed(harness, "d1", acl=acl_of(("user", "a@demo.test")))
    await upsert(harness, ref)
    embedded, fetched = harness.embedder.inputs, fetches(harness)
    chunk_ids = [c[0] for c in await harness.chunks("d1")]

    harness.connector.acls["d1"] = acl_of(("user", "b@demo.test"), ("anyone", None))
    await upsert(harness, ref)

    assert await harness.acl("d1") == {("user", "b@demo.test"), ("anyone", None)}
    assert harness.embedder.inputs == embedded
    assert fetches(harness) == fetched
    assert [c[0] for c in await harness.chunks("d1")] == chunk_ids


async def test_partial_acl_is_flagged_and_cleared(harness: Harness) -> None:
    ref = seed(harness, "d1", acl=acl_of(("user", "crawler@demo.test"), partial=True))
    await upsert(harness, ref)
    assert (await harness.row("d1"))["acl_partial"] is True  # type: ignore[index]
    assert await harness.acl("d1") == {("user", "crawler@demo.test")}

    harness.connector.acls["d1"] = acl_of(("user", "a@demo.test"))
    await upsert(harness, ref)
    assert (await harness.row("d1"))["acl_partial"] is False  # type: ignore[index]


async def test_content_edit_reindexes_only_that_document(harness: Harness) -> None:
    ref_a = seed(harness, "a", LONG_BODY)
    ref_b = seed(harness, "b", "Quarterly roadmap notes for the lab.")
    await upsert(harness, ref_a)
    await upsert(harness, ref_b)
    b_chunks = await harness.chunks("b")
    a_old_key = (await harness.row("a"))["minio_key"]  # type: ignore[index]
    inputs_before = harness.embedder.inputs

    edited = make_ref("a", version="2")
    harness.connector.put(edited, text_content("Completely new text about vacuum grippers."))
    await upsert(harness, edited)

    new_chunks = await harness.chunks("a")
    assert harness.embedder.inputs - inputs_before == len(new_chunks) == 1
    assert "vacuum" in new_chunks[0][2]
    assert await harness.chunks("b") == b_chunks
    row = await harness.row("a")
    assert row is not None and row["version"] == "2"
    # The previous original is gone, the new one is stored.
    assert a_old_key not in harness.store.objects
    assert row["minio_key"] in harness.store.objects


async def test_same_bytes_under_a_new_version_are_not_reembedded(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await upsert(harness, ref)
    embedded, fetched = harness.embedder.inputs, fetches(harness)
    chunk_ids = [c[0] for c in await harness.chunks("d1")]

    bumped = make_ref("d1", version="2")
    harness.connector.put(bumped, text_content("The robot arm gripper torque limit is 12 Nm."))
    await upsert(harness, bumped)

    assert fetches(harness) == fetched + 1  # it had to look...
    assert harness.embedder.inputs == embedded  # ...but found the same bytes
    assert [c[0] for c in await harness.chunks("d1")] == chunk_ids
    assert (await harness.row("d1"))["version"] == "2"  # type: ignore[index]


async def test_failed_embedding_keeps_the_old_chunks(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = seed(harness, "d1", LONG_BODY)
    await upsert(harness, ref)
    before = await harness.chunks("d1")
    old_hash = (await harness.row("d1"))["content_hash"]  # type: ignore[index]

    async def boom(texts: Any) -> Any:
        raise EmbeddingError("gateway down")

    monkeypatch.setattr(harness.embedder, "embed", boom)
    edited = make_ref("d1", version="2")
    harness.connector.put(edited, text_content("A different body entirely."))
    with pytest.raises(EmbeddingError):
        await upsert(harness, edited)

    assert await harness.chunks("d1") == before
    row = await harness.row("d1")
    assert row is not None
    assert row["status"] == "indexed" and row["content_hash"] == old_hash
    assert row["version"] == "1"


# --- skipped and failed -------------------------------------------------------------------------


async def test_skip_document_marks_skipped_and_removes_old_content(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await upsert(harness, ref)
    assert await harness.chunks("d1") and harness.store.objects

    harness.connector.contents.pop("d1")  # fetch() now raises SkipDocument("no content")
    bumped = make_ref("d1", version="2")
    harness.connector.documents["d1"] = bumped
    await upsert(harness, bumped)

    row = await harness.row("d1")
    assert row is not None
    assert row["status"] == "skipped" and row["skip_reason"] == "no content"
    assert row["content_hash"] is None and row["minio_key"] is None
    assert await harness.chunks("d1") == []
    assert harness.store.objects == {}


async def test_unsupported_type_is_skipped_and_leaves_no_object(harness: Harness) -> None:
    ref = seed(harness, "img", "not text", mime_type="image/png")
    await upsert(harness, ref)
    row = await harness.row("img")
    assert row is not None and row["status"] == "skipped"
    assert row["skip_reason"] and "unsupported" in row["skip_reason"]
    assert harness.store.objects == {}
    assert harness.embedder.inputs == 0


async def test_oversized_file_is_skipped_without_downloading() -> None:
    if env_urls() is None:
        pytest.skip("TEST_* env not set")
    h = await build_harness(settings=make_settings(max_file_bytes=100))
    try:
        ref = make_ref("big", size_bytes=1000)
        h.connector.put(ref, text_content("x" * 1000))
        await upsert(h, ref)
        row = await h.row("big")
        assert row is not None and row["status"] == "skipped"
        assert row["skip_reason"] == "file too large"
        assert fetches(h) == 0

        # Unknown size up front: caught after the download.
        ref2 = make_ref("big2")
        h.connector.put(ref2, text_content("x" * 1000))
        await upsert(h, ref2)
        assert (await h.row("big2"))["skip_reason"] == "file too large"  # type: ignore[index]
        assert h.store.objects == {}
    finally:
        await h.close()


async def test_empty_document_is_skipped(harness: Harness) -> None:
    ref = seed(harness, "empty", "   \n\n  ")
    await upsert(harness, ref)
    row = await harness.row("empty")
    assert row is not None and row["status"] == "skipped"
    assert harness.embedder.calls == 0


async def test_parse_failure_is_recorded_and_not_raised(harness: Harness) -> None:
    ref = seed(harness, "bad", "%PDF-1.4 this is not really a pdf", mime_type="application/pdf")
    await upsert(harness, ref)  # must not raise: a poison file is acked, not retried

    row = await harness.row("bad")
    assert row is not None and row["status"] == "failed"
    assert row["last_error"] and "%PDF" not in row["last_error"]
    assert harness.embedder.calls == 0
    assert harness.store.objects == {}  # the unusable original is not kept
    state = await harness.sync_state()
    assert state is not None and state["documents_failed"] == 1


# --- delete and reconcile -----------------------------------------------------------------------


async def test_trashed_document_is_deleted(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await upsert(harness, ref)
    assert harness.store.objects

    trashed = make_ref("d1", version="2", trashed=True)
    harness.connector.put(trashed)
    await upsert(harness, trashed)

    row = await harness.row("d1")
    assert row is not None
    assert row["status"] == "deleted" and row["deleted_at"] is not None
    assert row["content_hash"] is None and row["minio_key"] is None
    assert await harness.chunks("d1") == []
    assert await harness.acl("d1") == set()
    assert harness.store.objects == {}


async def test_delete_document_is_idempotent_and_keeps_the_row(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await upsert(harness, ref)
    await pipeline.delete_document(harness.ctx, harness.source_id, "d1")
    first = (await harness.row("d1"))["deleted_at"]  # type: ignore[index]
    # A retry after a failed MinIO cleanup must converge: re-plant an object and delete again.
    await harness.store.put(object_key(harness.source_id, "d1", "stale"), b"x", "text/plain")
    await pipeline.delete_document(harness.ctx, harness.source_id, "d1")

    row = await harness.row("d1")
    assert row is not None and row["status"] == "deleted"
    assert row["deleted_at"] == first
    assert harness.store.objects == {}
    # Deleting something we never saw is a no-op.
    await pipeline.delete_document(harness.ctx, harness.source_id, "never-seen")


async def test_a_deleted_document_can_come_back(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await upsert(harness, ref)
    await pipeline.delete_document(harness.ctx, harness.source_id, "d1")
    await upsert(harness, ref)
    row = await harness.row("d1")
    assert row is not None and row["status"] == "indexed" and row["deleted_at"] is None
    assert await harness.chunks("d1")


async def test_reconcile_catches_a_deletion_that_was_never_delivered(harness: Harness) -> None:
    keep = seed(harness, "keep")
    seed(harness, "gone")
    await upsert(harness, keep)
    await upsert(harness, "gone", snapshot=False)
    harness.connector.documents.pop("gone")  # vanished without a change-feed entry

    await pipeline.reconcile(harness.ctx, harness.source_id)

    assert await harness.statuses() == {"keep": "indexed", "gone": "deleted"}
    assert harness.recorder.external_ids(JobType.DOCUMENT_UPSERT.value) == ["keep"]
    assert all("gone" not in k for k in harness.store.objects)
    state = await harness.sync_state()
    assert state is not None and state["last_reconcile_at"] is not None


async def test_reconcile_ignores_an_empty_listing(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await upsert(harness, ref)
    harness.connector.documents.clear()
    await pipeline.reconcile(harness.ctx, harness.source_id)
    assert (await harness.row("d1"))["status"] == "indexed"  # type: ignore[index]


async def test_reconcile_prunes_orphan_entities() -> None:
    if env_urls() is None:
        pytest.skip("TEST_* env not set")
    name = f"Orphan-{uuid.uuid4().hex}"
    h = await build_harness()
    h.extra_entity_names.append(name)
    try:
        async with h.session_factory() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO brain.entities (type, name, normalized_name) "
                    "VALUES ('other', :n, :n)"
                ),
                {"n": name},
            )
        await pipeline.reconcile(h.ctx, h.source_id)
        async with h.session_factory() as session:
            left = await session.scalar(
                text("SELECT count(*) FROM brain.entities WHERE name = :n"), {"n": name}
            )
        assert left == 0
    finally:
        await h.close()


# --- classification -----------------------------------------------------------------------------


async def test_folder_rules_pick_the_nearest_ancestor_and_reclassify_needs_no_embedding(
    harness: Harness,
) -> None:
    await harness.set_config(
        {
            "default_level": "internal",
            "folder_rules": [{"folder_id": "hr", "level": "confidential"}],
        }
    )
    harness.connector.put(make_ref("hr", is_folder=True))
    harness.connector.put(make_ref("payroll", is_folder=True, parents=("hr",)))
    seed(harness, "plain")
    seed(harness, "in_hr", parents=("hr",))
    seed(harness, "in_payroll", parents=("payroll",))

    await pipeline.backfill(harness.ctx, harness.source_id)
    await harness.drain()

    assert {
        k: (await harness.row(k))["classification_level"] for k in ("plain", "in_hr", "in_payroll")
    } == {  # type: ignore[index]
        "plain": "internal",
        "in_hr": "confidential",
        "in_payroll": "confidential",  # inherited from hr
    }
    embedded = harness.embedder.inputs

    await harness.set_config(
        {
            "default_level": "internal",
            "folder_rules": [
                {"folder_id": "hr", "level": "confidential"},
                {"folder_id": "payroll", "level": "restricted"},
            ],
        }
    )
    await pipeline.reclassify(harness.ctx, harness.source_id)

    assert (await harness.row("in_payroll"))["classification_level"] == "restricted"  # type: ignore[index]
    assert (await harness.row("in_hr"))["classification_level"] == "confidential"  # type: ignore[index]
    assert harness.embedder.inputs == embedded
    assert fetches(harness) == 3  # only the original three, none from reclassify


async def test_moving_a_folder_requests_a_reclassify(harness: Harness) -> None:
    folder = make_ref("f1", is_folder=True, parents=("old",))
    await upsert(harness, folder)
    assert harness.recorder.of_type(JobType.SOURCE_RECLASSIFY.value) == []  # new folder
    await upsert(harness, make_ref("f1", is_folder=True, parents=("new",)))
    assert len(harness.recorder.of_type(JobType.SOURCE_RECLASSIFY.value)) == 1


# --- backfill and poll --------------------------------------------------------------------------


class RacyConnector(FakeConnector):
    """Mutates the source while a backfill is listing it."""

    async def backfill(self) -> AsyncIterator[DocumentRef]:  # type: ignore[override]
        first = True
        async for ref in super().backfill():
            yield ref
            if first:
                first = False
                self.put(make_ref("late"), text_content("Arrived during the backfill."))


async def test_change_during_backfill_is_not_lost() -> None:
    if env_urls() is None:
        pytest.skip("TEST_* env not set")
    racy = RacyConnector({})
    racy.put(make_ref("early1"), text_content("one"))
    racy.put(make_ref("early2"), text_content("two"))
    h = await build_harness(connector=racy)
    try:
        await pipeline.backfill(h.ctx, h.source_id)
        state = await h.sync_state()
        assert state is not None and state["cursor"] == "2"  # taken before the listing
        assert state["last_backfill_at"] is not None
        h.recorder.clear()

        await pipeline.poll_changes(h.ctx, h.source_id)

        assert "late" in h.recorder.external_ids(JobType.DOCUMENT_UPSERT.value)
    finally:
        await h.close()


async def test_backfill_publishes_upserts_with_snapshots_then_saves_the_cursor(
    harness: Harness,
) -> None:
    harness.connector.put(make_ref("fld", is_folder=True))
    seed(harness, "a", parents=("fld",))
    seed(harness, "b")

    await pipeline.backfill(harness.ctx, harness.source_id)

    published = harness.recorder.of_type(JobType.DOCUMENT_UPSERT.value)
    assert sorted(e.payload["external_id"] for e in published) == ["a", "b"]
    assert all(e.payload["ref"]["external_id"] == e.payload["external_id"] for e in published)
    state = await harness.sync_state()
    assert state is not None and state["cursor"] == "3"
    # Folders were written directly, before any document job could run.
    async with harness.session_factory() as session:
        folders = await session.scalar(
            text("SELECT count(*) FROM brain.drive_folders WHERE source_id = :s"),
            {"s": harness.source_id},
        )
    assert folders == 1


async def test_poll_turns_changes_into_jobs_and_saves_the_cursor_after(harness: Harness) -> None:
    seed(harness, "a")
    await pipeline.backfill(harness.ctx, harness.source_id)
    await harness.drain()
    harness.recorder.clear()

    seed(harness, "a", "edited once", version="2")
    seed(harness, "a", "edited twice", version="3")  # collapses with the previous change
    harness.connector.remove("gone")
    await pipeline.poll_changes(harness.ctx, harness.source_id)

    upserts = harness.recorder.of_type(JobType.DOCUMENT_UPSERT.value)
    deletes = harness.recorder.of_type(JobType.DOCUMENT_DELETE.value)
    assert [e.payload["ref"]["version"] for e in upserts] == ["3"]
    assert [e.payload["external_id"] for e in deletes] == ["gone"]
    state = await harness.sync_state()
    assert state is not None and state["cursor"] == str(len(harness.connector.change_log))
    assert state["last_poll_at"] is not None

    await harness.drain()
    assert "edited twice" in (await harness.chunks("a"))[0][2]


async def test_failed_publish_leaves_the_cursor_so_the_page_is_replayed(harness: Harness) -> None:
    seed(harness, "a")
    await pipeline.backfill(harness.ctx, harness.source_id)
    await harness.drain()
    before = (await harness.sync_state())["cursor"]  # type: ignore[index]
    seed(harness, "b")

    async def broken(envelope: Any) -> None:
        raise ConnectionError("broker down")

    harness.ctx.publisher.publish = broken  # type: ignore[method-assign]
    with pytest.raises(ConnectionError):
        await pipeline.poll_changes(harness.ctx, harness.source_id)
    assert (await harness.sync_state())["cursor"] == before  # type: ignore[index]


async def test_poll_without_a_cursor_asks_for_a_backfill(harness: Harness) -> None:
    seed(harness, "a")
    await pipeline.poll_changes(harness.ctx, harness.source_id)
    assert len(harness.recorder.of_type(JobType.SOURCE_BACKFILL.value)) == 1
    assert harness.recorder.of_type(JobType.DOCUMENT_UPSERT.value) == []


async def test_only_one_poll_per_source_runs_at_a_time(harness: Harness) -> None:
    seed(harness, "a")
    await pipeline.backfill(harness.ctx, harness.source_id)
    harness.recorder.clear()
    harness.connector.calls.clear()
    seed(harness, "b")

    async with source_lock(harness.engine, harness.source_id) as got:
        assert got
        await pipeline.poll_changes(harness.ctx, harness.source_id)  # skipped: lock is held
    assert harness.recorder.history == []
    assert not any(name == "changes" for name, _ in harness.connector.calls)

    await pipeline.poll_changes(harness.ctx, harness.source_id)  # lock free again
    assert harness.recorder.external_ids(JobType.DOCUMENT_UPSERT.value) == ["b"]


# --- concurrency and bookkeeping ----------------------------------------------------------------


async def test_parallel_upserts_of_one_document_end_consistent(harness: Harness) -> None:
    ref = seed(harness, "d1", LONG_BODY)
    await asyncio.gather(*(upsert(harness, ref) for _ in range(4)))

    chunks = await harness.chunks("d1")
    assert [c[1] for c in chunks] == list(range(len(chunks)))  # contiguous ordinals, no dupes
    assert harness.embedder.inputs == len(chunks)  # the first indexed it, the rest did nothing
    assert await harness.statuses() == {"d1": "indexed"}


async def test_disabled_source_is_a_noop(harness: Harness) -> None:
    ref = seed(harness, "d1")
    await harness.set_enabled(False)
    await upsert(harness, ref)
    await pipeline.backfill(harness.ctx, harness.source_id)
    await pipeline.poll_changes(harness.ctx, harness.source_id)
    assert await harness.statuses() == {}
    assert harness.recorder.history == []
    assert harness.connector.calls == []


async def test_unknown_source_is_a_noop(harness: Harness) -> None:
    await pipeline.upsert_document(harness.ctx, uuid.uuid4(), "x", None)
    await pipeline.reclassify(harness.ctx, uuid.uuid4())


async def test_unexpected_errors_are_recorded_as_a_type_on_the_sync_state(
    harness: Harness,
) -> None:
    await pipeline.record_source_error(harness.ctx, harness.source_id, ConnectionError("secret"))
    state = await harness.sync_state()
    assert state is not None and state["last_error"] == "ConnectionError"


# --- groups and extraction ----------------------------------------------------------------------


async def test_sync_groups_replaces_only_the_returned_groups(harness: Harness) -> None:
    group = f"it-{uuid.uuid4().hex[:8]}@demo.test"
    other = f"it-{uuid.uuid4().hex[:8]}@demo.test"
    harness.extra_group_ids += [group, other]
    harness.connector.groups = [
        GroupMembership(group_id=group, member_type="user", member_id="a@demo.test"),
        GroupMembership(group_id=group, member_type="user", member_id="b@demo.test"),
        GroupMembership(group_id=group, member_type="group", member_id=other),
        GroupMembership(group_id=group, member_type="user", member_id="a@demo.test"),  # dupe
    ]
    async with harness.session_factory() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO brain.principal_groups (group_id, member_type, member_id) VALUES "
                "(:g, 'user', 'stale@demo.test'), (:o, 'user', 'untouched@demo.test')"
            ),
            {"g": group, "o": other},
        )

    await pipeline.sync_groups(harness.ctx, harness.source_id)

    async with harness.session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT group_id, member_type, member_id FROM brain.principal_groups "
                    "WHERE group_id IN (:g, :o)"
                ),
                {"g": group, "o": other},
            )
        ).all()
    assert sorted(rows) == sorted(
        [
            (group, "user", "a@demo.test"),
            (group, "user", "b@demo.test"),
            (group, "group", other),
            (other, "user", "untouched@demo.test"),  # not returned this time: left alone
        ]
    )
    state = await harness.sync_state()
    assert state is not None and state["last_group_sync_at"] is not None


async def test_entity_extraction_is_capped_and_best_effort() -> None:
    if env_urls() is None:
        pytest.skip("TEST_* env not set")
    name = f"Acme-{uuid.uuid4().hex[:10]}"
    extractor = FakeExtractor([ExtractionResult(entities=[ExtractedEntity(name=name, type="org")])])
    h = await build_harness(
        extractor=extractor, settings=make_settings(entity_max_chunks_per_doc=2)
    )
    h.extra_entity_names.append(name)
    try:
        ref = seed(h, "d1", LONG_BODY)
        await upsert(h, ref)
        chunk_count = len(await h.chunks("d1"))
        assert chunk_count > 2
        async with h.session_factory() as session:
            mentions = await session.scalar(
                text(
                    "SELECT count(*) FROM brain.entity_mentions m JOIN brain.entities e "
                    "ON e.id = m.entity_id WHERE e.name = :n"
                ),
                {"n": name},
            )
        assert mentions == 2  # capped at ENTITY_MAX_CHUNKS_PER_DOC
        assert extractor.calls == 1

        # Unchanged content never calls the extractor again.
        await upsert(h, ref)
        assert extractor.calls == 1

        # A crashing extractor never fails ingestion.
        class Boom:
            async def extract(self, title: Any, chunks: Any) -> Any:
                raise RuntimeError("model exploded")

        h.ctx.extractor = Boom()  # type: ignore[assignment]
        edited = make_ref("d1", version="2")
        h.connector.put(edited, text_content("Fresh content for a fresh extraction."))
        await upsert(h, edited)
        assert (await h.row("d1"))["status"] == "indexed"  # type: ignore[index]
    finally:
        await h.close()


async def test_ingest_document_spans_carry_outcome_and_counts(harness: Harness) -> None:
    spans = RecordingSpans()
    harness.ctx.spans = spans
    ref = seed(harness, "sp1")
    await upsert(harness, ref)
    await upsert(harness, ref)  # same version: nothing to do
    first, second = spans.named("ingest.document")
    assert first["outcome"] == "indexed" and first["chunks"] >= 1
    assert first["mime_type"] == "text/plain"
    assert second["outcome"] == "unchanged"
    assert all("SECRET" not in repr(a) and "gripper" not in repr(a) for a in (first, second))
