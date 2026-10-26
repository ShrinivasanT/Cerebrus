"""FakeDriveClient: change feed, mutations, persistence."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from cb_connectors.google_drive import (
    DriveNotFoundError,
    DrivePermissionError,
    FakeDriveClient,
    ManifestPermission,
)

G = "application/vnd.google-apps."


def write_manifest(tmp_path: Path) -> Path:
    (tmp_path / "doc.md").write_text("# Robot arm\ngripper torque")
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1 original")
    t = datetime(2024, 1, 1, tzinfo=UTC).isoformat()
    manifest = {
        "domain": "demo.test",
        "crawler_email": "crawler@demo.test",
        "items": [
            {"id": "fld", "name": "Eng", "mime_type": G + "folder", "modified_at": t},
            {"id": "fld2", "name": "HR", "mime_type": G + "folder", "modified_at": t},
            {
                "id": "doc",
                "name": "Robot",
                "mime_type": G + "document",
                "parents": ["fld"],
                "modified_at": t,
                "content_file": "doc.md",
                "content_mime_type": "text/markdown",
                "permissions": [{"type": "user", "email": "ann@demo.test"}],
            },
            {
                "id": "pdf",
                "name": "A",
                "mime_type": "application/pdf",
                "parents": ["fld"],
                "modified_at": t,
                "content_file": "a.pdf",
                "content_mime_type": "application/pdf",
                "permissions": [{"type": "domain", "domain": "demo.test"}],
            },
            {
                "id": "locked",
                "name": "L",
                "mime_type": "application/pdf",
                "modified_at": t,
                "content_file": "a.pdf",
                "permissions_error": "forbidden",
            },
            {
                "id": "old",
                "name": "Old",
                "mime_type": G + "document",
                "modified_at": t,
                "trashed": True,
            },
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    return path


async def test_listing_excludes_trashed_and_has_metadata(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    files = {f["id"]: f async for f in c.iter_files()}
    assert set(files) == {"fld", "fld2", "doc", "pdf", "locked"}
    assert files["pdf"]["md5Checksum"] and files["pdf"]["size"] == str(len(b"%PDF-1 original"))
    assert "md5Checksum" not in files["doc"]
    assert files["doc"]["parents"] == ["fld"]
    old = await c.get_file("old")
    assert old is not None and old["trashed"] is True
    assert await c.get_file("missing") is None
    assert await c.crawler_identity() == "crawler@demo.test"


async def test_export_and_download_rules(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    assert (await c.export_file("doc", "text/markdown")).startswith(b"# Robot")
    assert await c.download_file("pdf") == b"%PDF-1 original"
    with pytest.raises(DrivePermissionError):
        await c.download_file("doc")
    with pytest.raises(DrivePermissionError):
        await c.export_file("pdf", "text/plain")
    with pytest.raises(DriveNotFoundError):
        await c.download_file("nope")


async def test_permissions_and_forbidden(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    perms = await c.list_permissions("pdf")
    assert perms[0]["type"] == "domain" and perms[0]["allowFileDiscovery"] is True
    with pytest.raises(DrivePermissionError):
        await c.list_permissions("locked")


async def test_changes_feed_for_every_mutation(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    cursor = await c.get_start_page_token()
    assert cursor == "0"
    c.edit("pdf", b"%PDF-1 edited")
    c.share("doc", ManifestPermission(type="user", email="bob@demo.test"))
    c.unshare("doc", "ANN@demo.test", "user")
    c.trash("doc")
    c.move("pdf", "fld2")
    c.delete("locked")
    page = await c.list_changes(cursor)
    assert page.new_start_page_token == "6" and page.next_page_token is None
    ids = [(ch["fileId"], ch["removed"]) for ch in page.changes]
    assert ids == [
        ("pdf", False),
        ("doc", False),
        ("doc", False),
        ("doc", False),
        ("pdf", False),
        ("locked", True),
    ]
    # Nothing new after the returned token; an old token replays the tail.
    assert (await c.list_changes("6")).changes == []
    assert len((await c.list_changes("5")).changes) == 1

    pdf = await c.get_file("pdf")
    assert pdf is not None and pdf["parents"] == ["fld2"] and pdf["version"] == "2"
    assert await c.download_file("pdf") == b"%PDF-1 edited"
    doc = await c.get_file("doc")
    assert doc is not None and doc["trashed"] is True
    emails = [p.get("emailAddress") for p in await c.list_permissions("doc")]
    assert emails == ["bob@demo.test"]
    assert await c.get_file("locked") is None
    assert "locked" not in {f["id"] async for f in c.iter_files()}


async def test_edit_changes_md5_and_native_version(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    before = await c.get_file("pdf")
    c.edit("pdf", b"different")
    c.edit("doc", b"# new text")
    after = await c.get_file("pdf")
    assert before and after and before["md5Checksum"] != after["md5Checksum"]
    assert (await c.export_file("doc", "text/markdown")) == b"# new text"
    doc = await c.get_file("doc")
    assert doc is not None and doc["version"] == "2"


async def test_unknown_id_mutation_raises(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    with pytest.raises(KeyError):
        c.trash("nope")


async def test_unshare_domain(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    c.unshare("pdf", "demo.test", "domain")
    assert await c.list_permissions("pdf") == []


async def test_state_persists_across_instances_and_reloads(tmp_path: Path) -> None:
    manifest, state = write_manifest(tmp_path), tmp_path / "state" / "s.json"
    worker = FakeDriveClient(manifest, state)
    cursor = await worker.get_start_page_token()

    # Another "process" mutates; the worker's next read sees it via the mtime reload.
    script = FakeDriveClient(manifest, state)
    script.edit("pdf", b"from script")
    script.trash("doc")

    page = await worker.list_changes(cursor)
    assert [c["fileId"] for c in page.changes] == ["pdf", "doc"]
    assert await worker.download_file("pdf") == b"from script"

    # A fresh instance starts from the persisted state, log included.
    third = FakeDriveClient(manifest, state)
    assert await third.get_start_page_token() == "2"
    # And the worker's own mutation is visible to the script.
    worker.share("pdf", ManifestPermission(type="anyone", allow_file_discovery=False))
    perms = await script.list_permissions("pdf")
    assert perms[-1]["type"] == "anyone" and perms[-1]["allowFileDiscovery"] is False
    assert await script.get_start_page_token() == "3"


async def test_manifest_change_replaces_stale_state_and_keeps_cursors(tmp_path: Path) -> None:
    manifest, state = write_manifest(tmp_path), tmp_path / "state" / "s.json"
    old = FakeDriveClient(manifest, state)
    old.edit("pdf", b"edited under the old manifest")
    cursor = await old.get_start_page_token()

    # A new corpus version: move the doc and drop the second folder.
    data = json.loads(manifest.read_text())
    data["items"] = [i for i in data["items"] if i["id"] != "fld2"]
    for item in data["items"]:
        if item["id"] == "doc":
            item["parents"] = []
    manifest.write_text(json.dumps(data))

    fresh = FakeDriveClient(manifest, state)
    assert (await fresh.get_file("doc"))["parents"] == []
    assert await fresh.download_file("pdf") == b"%PDF-1 original"  # stale edit dropped
    page = await fresh.list_changes(cursor)  # the old cursor is still valid
    changed = {c["fileId"]: c["removed"] for c in page.changes}
    assert changed["doc"] is False and changed["fld2"] is True


async def test_watch_and_groups_are_inert(tmp_path: Path) -> None:
    c = FakeDriveClient(write_manifest(tmp_path))
    ch = await c.watch_changes("0", "cb-1", "tok", "https://x.test")
    assert ch["resourceId"] and int(ch["expiration"]) > 0
    await c.stop_channel("cb-1", ch["resourceId"])
    assert [g async for g in c.iter_groups()] == []
    assert [m async for m in c.iter_group_members("g")] == []


async def test_fake_group_sync_through_the_connector_resolves_nesting(tmp_path: Path) -> None:
    from cb_connectors.google_drive import GoogleDriveConnector

    manifest_path = write_manifest(tmp_path)
    raw = json.loads(manifest_path.read_text())
    raw["groups"] = [
        {
            "email": "Eng@demo.test",
            "members": [
                {"type": "user", "email": "alice@demo.test"},
                {"type": "group", "email": "robotics@demo.test"},
            ],
        },
        {"email": "robotics@demo.test", "members": [{"type": "user", "email": "bob@demo.test"}]},
    ]
    manifest_path.write_text(json.dumps(raw))
    conn = GoogleDriveConnector({}, FakeDriveClient(manifest_path))
    rows = {(m.group_id, m.member_type, m.member_id) async for m in conn.sync_groups()}
    assert rows == {
        ("eng@demo.test", "user", "alice@demo.test"),
        ("eng@demo.test", "group", "robotics@demo.test"),
        ("robotics@demo.test", "user", "bob@demo.test"),
    }


async def test_fake_group_sync_is_empty_without_groups(tmp_path: Path) -> None:
    client = FakeDriveClient(write_manifest(tmp_path))
    assert [g async for g in client.iter_groups()] == []
    assert [m async for m in client.iter_group_members("eng@demo.test")] == []
