"""HttpDriveClient against httpx.MockTransport with hand-written Google-shaped JSON."""

import json
from typing import Any

import httpx
import pytest
from google.auth.credentials import Credentials

from cb_connectors.base import DocumentRef, SkipDocument
from cb_connectors.google_drive import (
    DriveApiError,
    DriveNotFoundError,
    DrivePermissionError,
    GoogleDriveConnector,
    HttpDriveClient,
)
from cb_connectors.google_drive.connector import _to_ref


class StubCreds(Credentials):  # type: ignore[misc]
    def __init__(self, valid: bool = True) -> None:
        super().__init__()
        self.token = "tok-1"
        self._valid = valid
        self.refreshed = 0

    @property
    def valid(self) -> bool:
        return self._valid

    def refresh(self, request: Any) -> None:
        self.refreshed += 1
        self.token = "tok-2"
        self._valid = True


class Harness:
    def __init__(self, handler: Any, creds: Credentials | None = None, **kw: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []

        async def sleep(d: float) -> None:
            self.sleeps.append(d)

        def wrapped(req: httpx.Request) -> httpx.Response:
            self.requests.append(req)
            result: httpx.Response = handler(req)
            return result

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
        self.client = HttpDriveClient(creds or StubCreds(), http=self.http, sleep=sleep, **kw)


def err(status: int, reason: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": status, "errors": [{"reason": reason}]}})


FILE = {
    "id": "f1",
    "name": "Doc",
    "mimeType": "application/vnd.google-apps.document",
    "modifiedTime": "2024-05-01T10:00:00.000Z",
    "version": "12",
    "parents": ["root1"],
    "webViewLink": "https://docs.google.com/document/d/f1/edit",
}


async def test_files_pagination_and_params() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "pageToken" not in req.url.params:
            return httpx.Response(200, json={"files": [FILE], "nextPageToken": "p2"})
        assert req.url.params["pageToken"] == "p2"
        return httpx.Response(200, json={"files": [{**FILE, "id": "f2"}]})

    h = Harness(handler)
    ids = [f["id"] async for f in h.client.iter_files()]
    assert ids == ["f1", "f2"]
    q = h.requests[0].url.params
    assert q["supportsAllDrives"] == "true"
    assert q["includeItemsFromAllDrives"] == "true"
    assert q["corpora"] == "allDrives"
    assert "md5Checksum" in q["fields"]
    assert h.requests[0].url.host == "www.googleapis.com"
    assert h.requests[0].headers["authorization"] == "Bearer tok-1"


async def test_shared_drive_listing_params() -> None:
    h = Harness(lambda r: httpx.Response(200, json={"files": []}))
    assert [f async for f in h.client.iter_files("drv1")] == []
    q = h.requests[0].url.params
    assert q["corpora"] == "drive" and q["driveId"] == "drv1"


async def test_changes_feed() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/changes/startPageToken"):
            return httpx.Response(
                200, json={"kind": "drive#startPageToken", "startPageToken": "100"}
            )
        assert path.endswith("/changes")
        if req.url.params["pageToken"] == "100":
            return httpx.Response(
                200,
                json={
                    "nextPageToken": "101",
                    "changes": [{"fileId": "f1", "removed": False, "file": FILE}],
                },
            )
        return httpx.Response(
            200,
            json={
                "newStartPageToken": "102",
                "changes": [{"fileId": "gone", "removed": True}],
            },
        )

    h = Harness(handler)
    assert await h.client.get_start_page_token() == "100"
    first = await h.client.list_changes("100")
    assert first.next_page_token == "101" and first.changes[0]["file"]["id"] == "f1"
    last = await h.client.list_changes("101")
    assert last.new_start_page_token == "102"
    assert h.requests[1].url.params["includeRemoved"] == "true"

    # The connector follows pages to the end and returns the final start token.
    conn = GoogleDriveConnector({}, h.client)
    page = await conn.changes("100")
    assert page.next_cursor == "102"
    assert [(c.external_id, c.removed) for c in page.changes] == [("f1", False), ("gone", True)]
    assert page.changes[0].document is not None
    assert page.changes[0].document.version == "12"


async def test_retries_429_and_5xx_with_backoff() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return err(429, "rateLimitExceeded")
        if calls["n"] == 2:
            return httpx.Response(503)
        return httpx.Response(200, json=FILE)

    h = Harness(handler)
    assert (await h.client.get_file("f1")) == FILE
    assert calls["n"] == 3
    assert len(h.sleeps) == 2
    assert 0.25 <= h.sleeps[0] <= 0.75 and 0.5 <= h.sleeps[1] <= 1.5  # exponential + jitter


async def test_retries_403_rate_limit_then_gives_up() -> None:
    h = Harness(lambda r: err(403, "userRateLimitExceeded"))
    with pytest.raises(DriveApiError) as ei:
        await h.client.get_file("f1")
    assert ei.value.status == 403 and not isinstance(ei.value, DrivePermissionError)
    assert len(h.requests) == 5
    assert len(h.sleeps) == 4


async def test_transport_error_retried() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json=FILE)

    h = Harness(handler)
    assert await h.client.get_file("f1") is not None


async def test_get_file_404_is_none_and_other_errors_raise() -> None:
    h = Harness(lambda r: err(404, "notFound"))
    assert await h.client.get_file("nope") is None
    with pytest.raises(DriveNotFoundError):
        await h.client.download_file("nope")
    h2 = Harness(lambda r: err(400, "badRequest"))
    with pytest.raises(DriveApiError) as ei:
        await h2.client.get_file("x")
    assert len(h2.requests) == 1
    assert "badRequest" in str(ei.value)


async def test_permissions_paginate() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "pageToken" not in req.url.params:
            return httpx.Response(
                200,
                json={
                    "nextPageToken": "n",
                    "permissions": [
                        {"id": "1", "type": "user", "emailAddress": "A@x.test", "role": "owner"}
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "permissions": [
                    {"id": "2", "type": "anyone", "allowFileDiscovery": True, "role": "reader"}
                ]
            },
        )

    h = Harness(handler)
    conn = GoogleDriveConnector({}, h.client)
    acl = await conn.sync_acl(DocumentRef(source="google_drive", external_id="f1"))
    assert not acl.partial
    assert [(e.principal_type, e.principal_id) for e in acl.entries] == [
        ("user", "a@x.test"),
        ("anyone", None),
    ]
    assert "supportsAllDrives" in h.requests[0].url.params


async def test_permissions_403_gives_partial_acl() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/about"):
            return httpx.Response(200, json={"user": {"emailAddress": "Me@Gmail.com"}})
        return err(403, "insufficientFilePermissions")

    h = Harness(handler)
    conn = GoogleDriveConnector({}, h.client)
    acl = await conn.sync_acl(DocumentRef(source="google_drive", external_id="f1"))
    assert acl.partial
    assert [(e.principal_type, e.principal_id) for e in acl.entries] == [("user", "me@gmail.com")]


async def test_export_vs_download() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/export"):
            assert req.url.params["mimeType"] == "text/markdown"
            return httpx.Response(200, content=b"# hello")
        assert req.url.params["alt"] == "media"
        return httpx.Response(200, content=b"%PDF-bytes")

    h = Harness(handler)
    conn = GoogleDriveConnector({}, h.client)
    doc = await conn.fetch(_to_ref(FILE))
    assert doc.data == b"# hello" and doc.mime_type == "text/markdown"
    pdf = await conn.fetch(_to_ref({**FILE, "mimeType": "application/pdf", "id": "p"}))
    assert pdf.data == b"%PDF-bytes" and pdf.mime_type == "application/pdf"
    assert h.requests[1].url.path.endswith("/files/p")


async def test_export_error_becomes_skip() -> None:
    h = Harness(lambda r: err(403, "exportSizeLimitExceeded"))
    conn = GoogleDriveConnector({}, h.client)
    with pytest.raises(SkipDocument, match="export failed"):
        await conn.fetch(_to_ref(FILE))
    # 5xx is not a skip: it propagates for retry.
    h2 = Harness(lambda r: httpx.Response(500), max_attempts=2)
    with pytest.raises(DriveApiError):
        await GoogleDriveConnector({}, h2.client).fetch(_to_ref(FILE))


async def test_token_refresh_and_no_secret_in_errors() -> None:
    creds = StubCreds(valid=False)
    h = Harness(lambda r: err(400, "badRequest"), creds=creds)
    with pytest.raises(DriveApiError) as ei:
        await h.client.get_file("x")
    assert creds.refreshed == 1
    assert h.requests[0].headers["authorization"] == "Bearer tok-2"
    assert "tok-" not in str(ei.value)


async def test_watch_and_stop() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/changes/watch"):
            body = json.loads(req.content)
            assert body["type"] == "web_hook" and body["token"] == "T"
            assert req.url.params["pageToken"] == "55"
            return httpx.Response(
                200, json={"id": body["id"], "resourceId": "res-9", "expiration": "1893456000000"}
            )
        assert req.url.path.endswith("/channels/stop")
        return httpx.Response(204)

    h = Harness(handler)
    conn = GoogleDriveConnector({}, h.client)
    resource, expires = await conn.watch("55", "cb-x", "T", "https://x.test/hook")
    assert resource == "res-9" and expires.year == 2030
    await conn.stop_watch("cb-x", "res-9")
    assert len(h.requests) == 2


async def test_groups_service_account_mode() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "admin.googleapis.com"
        p = req.url.path
        if p.endswith("/groups"):
            assert req.url.params["domain"] == "demo.test"
            return httpx.Response(200, json={"groups": [{"id": "1", "email": "Eng@demo.test"}]})
        assert p.endswith("/groups/eng@demo.test/members")
        return httpx.Response(
            200,
            json={
                "members": [
                    {"email": "Ann@demo.test", "type": "USER", "status": "ACTIVE"},
                    {"email": "sub@demo.test", "type": "GROUP"},
                    {"email": "x", "type": "CUSTOMER"},
                ]
            },
        )

    h = Harness(handler, admin_email="admin@demo.test", group_sync=True)
    conn = GoogleDriveConnector({}, h.client)
    got = [(m.group_id, m.member_type, m.member_id) async for m in conn.sync_groups()]
    assert got == [
        ("eng@demo.test", "user", "ann@demo.test"),
        ("eng@demo.test", "group", "sub@demo.test"),
    ]


async def test_groups_unsupported_in_oauth_mode() -> None:
    h = Harness(lambda r: pytest.fail("no call expected"))
    conn = GoogleDriveConnector({}, h.client)
    assert [m async for m in conn.sync_groups()] == []
