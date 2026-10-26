"""Connector config validation, registry wiring, auth errors and end-to-end over the fake."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import cb_connectors.google_drive  # noqa: F401  (registers the connector)
from cb_connectors import InvalidConnectorConfigError, SkipDocument, registry
from cb_connectors.google_drive import (
    DriveAuthError,
    FakeDriveClient,
    GoogleDriveConfig,
    GoogleDriveConnector,
    ManifestPermission,
    build_drive_client,
)

G = "application/vnd.google-apps."


def write_manifest(tmp_path: Path) -> Path:
    (tmp_path / "doc.md").write_text("# Robot arm")
    (tmp_path / "big.bin").write_bytes(b"x" * 100)
    t = datetime(2024, 1, 1, tzinfo=UTC).isoformat()
    items = [
        {"id": "fld", "name": "HR", "mime_type": G + "folder", "modified_at": t},
        {
            "id": "sub",
            "name": "Pay",
            "mime_type": G + "folder",
            "parents": ["fld"],
            "modified_at": t,
        },
        {
            "id": "doc",
            "name": "Robot",
            "mime_type": G + "document",
            "parents": ["sub"],
            "modified_at": t,
            "content_file": "doc.md",
            "content_mime_type": "text/markdown",
            "permissions": [
                {"type": "user", "email": "Ann@demo.test", "role": "owner"},
                {"type": "anyone", "allow_file_discovery": False},
            ],
        },
        {
            "id": "big",
            "name": "Big",
            "mime_type": "application/pdf",
            "modified_at": t,
            "content_file": "big.bin",
            "permissions_error": "forbidden",
        },
        {"id": "form", "name": "F", "mime_type": G + "form", "modified_at": t},
        {"id": "png", "name": "P", "mime_type": "image/png", "modified_at": t},
    ]
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps({"domain": "demo.test", "crawler_email": "Crawler@demo.test", "items": items})
    )
    return path


# --- config ------------------------------------------------------------------------------------


def test_config_defaults_and_registration() -> None:
    cfg = GoogleDriveConfig()
    assert (cfg.default_level, cfg.folder_rules, cfg.shared_drive_ids) == ("internal", [], [])
    assert registry.get("google_drive") is GoogleDriveConnector
    assert GoogleDriveConnector.config_model is GoogleDriveConfig
    ok = registry.validate_config(
        "google_drive",
        {"default_level": "internal", "folder_rules": [{"folder_id": "a", "level": "restricted"}]},
    )
    assert isinstance(ok, GoogleDriveConfig) and ok.folder_rules[0].level == "restricted"


@pytest.mark.parametrize(
    "bad",
    [
        {"unknown": 1},
        {"default_level": ""},
        {"default_level": "  "},
        {"folder_rules": [{"folder_id": "a"}]},
        {"folder_rules": [{"folder_id": "", "level": "x"}]},
        {"folder_rules": [{"folder_id": "a", "level": "x", "extra": 1}]},
        {"shared_drive_ids": "abc"},
    ],
)
def test_config_rejects(bad: dict[str, object]) -> None:
    with pytest.raises(InvalidConnectorConfigError):
        registry.validate_config("google_drive", bad)


def test_config_error_does_not_leak_values() -> None:
    with pytest.raises(InvalidConnectorConfigError) as ei:
        registry.validate_config("google_drive", {"default_level": 5, "secret_thing": "hunter2"})
    assert "hunter2" not in str(ei.value)


def test_connector_requires_client() -> None:
    with pytest.raises(RuntimeError):
        _ = GoogleDriveConnector({}).client


# --- auth --------------------------------------------------------------------------------------


def test_build_fake_client(tmp_path: Path) -> None:
    assert isinstance(
        build_drive_client("fake", manifest_path=write_manifest(tmp_path)), FakeDriveClient
    )
    with pytest.raises(DriveAuthError, match="DEMO_DRIVE_MANIFEST"):
        build_drive_client("fake")


def test_missing_credential_files_name_the_env_var(tmp_path: Path) -> None:
    with pytest.raises(DriveAuthError, match="GOOGLE_OAUTH_TOKEN_FILE"):
        build_drive_client("oauth")
    with pytest.raises(DriveAuthError, match="GOOGLE_OAUTH_TOKEN_FILE"):
        build_drive_client("oauth", oauth_token_file=tmp_path / "nope.json")
    with pytest.raises(DriveAuthError, match="GOOGLE_SERVICE_ACCOUNT_FILE"):
        build_drive_client("service_account", admin_email="a@b.c")
    key = tmp_path / "sa.json"
    key.write_text("{}")
    with pytest.raises(DriveAuthError, match="GOOGLE_ADMIN_EMAIL"):
        build_drive_client("service_account", service_account_file=key)


def test_invalid_credential_file_does_not_echo_contents(tmp_path: Path) -> None:
    bad = tmp_path / "t.json"
    bad.write_text('{"client_secret": "TOP-SECRET"}')
    with pytest.raises(DriveAuthError) as ei:
        build_drive_client("oauth", oauth_token_file=bad)
    assert "TOP-SECRET" not in str(ei.value)
    with pytest.raises(DriveAuthError) as ei2:
        build_drive_client("service_account", service_account_file=bad, admin_email="a@b.c")
    assert "TOP-SECRET" not in str(ei2.value)


# --- end to end over the fake ------------------------------------------------------------------


def make(
    tmp_path: Path, config: dict[str, object] | None = None, **kw: int
) -> tuple[GoogleDriveConnector, FakeDriveClient]:
    client = FakeDriveClient(write_manifest(tmp_path), tmp_path / "state.json")
    return GoogleDriveConnector(config or {}, client, **kw), client


async def test_backfill_folders_first_and_mapping(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    refs = [r async for r in conn.backfill()]
    assert [r.is_folder for r in refs] == [True, True, False, False, False, False]
    by_id = {r.external_id: r for r in refs}
    doc = by_id["doc"]
    assert doc.source == "google_drive"
    assert doc.url == "https://fake.drive.local/doc"
    assert doc.parents == ("sub",) and doc.version == "1" and doc.title == "Robot"
    assert doc.modified_at == datetime(2024, 1, 1, tzinfo=UTC)
    assert by_id["big"].size_bytes == 100 and by_id["big"].version  # md5 as version
    assert not doc.trashed


async def test_fetch_export_download_and_skips(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    by_id = {r.external_id: r async for r in conn.backfill()}
    content = await conn.fetch(by_id["doc"])
    assert content.data == b"# Robot arm" and content.mime_type == "text/markdown"
    assert (await conn.fetch(by_id["big"])).mime_type == "application/pdf"
    for ext_id, reason in [("fld", "folder"), ("form", "Form"), ("png", "image")]:
        with pytest.raises(SkipDocument, match=reason):
            await conn.fetch(by_id[ext_id])


async def test_fetch_too_large(tmp_path: Path) -> None:
    conn, _ = make(tmp_path, max_bytes=50)
    by_id = {r.external_id: r async for r in conn.backfill()}
    with pytest.raises(SkipDocument, match="too large"):
        await conn.fetch(by_id["big"])  # by listed size
    # Without a size in metadata, the downloaded length is checked.
    with pytest.raises(SkipDocument, match="too large"):
        await conn.fetch(by_id["big"].model_copy(update={"size_bytes": None}))


async def test_fetch_gone_is_skip(tmp_path: Path) -> None:
    conn, client = make(tmp_path)
    by_id = {r.external_id: r async for r in conn.backfill()}
    client.delete("big")
    with pytest.raises(SkipDocument, match="not found"):
        await conn.fetch(by_id["big"])


async def test_acl_full_and_partial(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    by_id = {r.external_id: r async for r in conn.backfill()}
    acl = await conn.sync_acl(by_id["doc"])
    assert not acl.partial
    assert [(e.principal_type, e.principal_id, e.role) for e in acl.entries] == [
        ("user", "ann@demo.test", "owner")
    ]  # link-only anyone dropped
    partial = await conn.sync_acl(by_id["big"])
    assert partial.partial
    assert [(e.principal_type, e.principal_id) for e in partial.entries] == [
        ("user", "crawler@demo.test")
    ]


async def test_changes_cursor_flow(tmp_path: Path) -> None:
    conn, client = make(tmp_path)
    cursor = await conn.start_cursor()
    assert (await conn.changes(cursor)).changes == []

    client.edit("doc", b"# v2")
    client.share("doc", ManifestPermission(type="domain", domain="demo.test"))
    client.trash("big")
    client.delete("png")
    page = await conn.changes(cursor)
    assert [(c.external_id, c.removed) for c in page.changes] == [
        ("doc", False),
        ("doc", False),
        ("big", False),
        ("png", True),
    ]
    assert page.changes[0].document is not None and page.changes[0].document.version == "2"
    assert page.changes[2].document is not None and page.changes[2].document.trashed
    assert page.changes[3].document is None
    assert (await conn.changes(page.next_cursor)).changes == []

    doc = await conn.get_document("doc")
    assert doc is not None
    acl = await conn.sync_acl(doc)
    assert ("domain", "demo.test") in [(e.principal_type, e.principal_id) for e in acl.entries]
    assert await conn.get_document("png") is None


async def test_shared_drive_scope_filters_changes(tmp_path: Path) -> None:
    conn, client = make(tmp_path, {"shared_drive_ids": ["drv"]})
    # The fake has no shared drives, so nothing is in scope.
    cursor = await conn.start_cursor()
    client.edit("doc", b"x")
    assert (await conn.changes(cursor)).changes == []
    assert [r async for r in conn.backfill()] != []  # fake ignores drive id for listing


async def test_watch_roundtrip_and_groups_empty(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    resource, expires = await conn.watch("0", "cb-x", "tok", "https://x.test/hook")
    assert resource and expires > datetime.now(UTC)
    await conn.stop_watch("cb-x", resource)
    assert [m async for m in conn.sync_groups()] == []
