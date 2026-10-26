"""Low-level Drive API surface used by the connector, with a real and a fake implementation.

Both implementations return Google's own JSON shapes (plain dicts), so the connector maps them
the same way. Neither ever logs tokens or file content; error messages carry only an HTTP status
and Google's short ``reason`` code.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import random
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import httpx
from google.auth.credentials import Credentials
from google.auth.transport.requests import Request

from cb_connectors.google_drive.export import is_native
from cb_connectors.google_drive.manifest import (
    FOLDER_MIME,
    Manifest,
    ManifestItem,
    ManifestPermission,
)

logger = logging.getLogger(__name__)

DRIVE_BASE = "https://www.googleapis.com/drive/v3"
ADMIN_BASE = "https://admin.googleapis.com/admin/directory/v1"

FILE_FIELDS = (
    "id,name,mimeType,modifiedTime,version,md5Checksum,parents,size,webViewLink,trashed,driveId"
)
PERMISSION_FIELDS = "id,type,emailAddress,domain,role,allowFileDiscovery,deleted,pendingOwner"

RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})


class DriveApiError(Exception):
    """A Drive/Admin API call failed. The message holds only the status and reason code."""

    def __init__(self, status: int, reason: str | None = None) -> None:
        super().__init__(f"Drive API error: HTTP {status}" + (f" ({reason})" if reason else ""))
        self.status = status
        self.reason = reason


class DriveNotFoundError(DriveApiError):
    """HTTP 404: the item does not exist or is not visible to the crawling identity."""


class DrivePermissionError(DriveApiError):
    """HTTP 403 that is not a rate limit: the crawling identity lacks rights."""


@dataclass(frozen=True, slots=True)
class ChangesResult:
    """One page of ``changes.list``. Exactly one of the two tokens is set."""

    changes: list[dict[str, Any]] = field(default_factory=list)
    next_page_token: str | None = None
    new_start_page_token: str | None = None


class DriveClient(Protocol):
    """The Drive calls the connector needs. Items are Google's JSON (``FILE_FIELDS``)."""

    async def crawler_identity(self) -> str:
        """Email of the identity the crawl runs as (used for partial ACLs)."""
        ...

    async def get_start_page_token(self) -> str: ...

    async def list_changes(self, page_token: str) -> ChangesResult: ...

    def iter_files(self, drive_id: str | None = None) -> AsyncIterator[dict[str, Any]]:
        """Every non-trashed item (folders included); one shared drive, or all reachable."""
        ...

    async def get_file(self, file_id: str) -> dict[str, Any] | None:
        """File metadata, or None when it does not exist / is not visible."""
        ...

    async def export_file(self, file_id: str, mime_type: str) -> bytes: ...

    async def download_file(self, file_id: str) -> bytes: ...

    async def list_permissions(self, file_id: str) -> list[dict[str, Any]]:
        """Raises ``DrivePermissionError`` when the permissions cannot be read."""
        ...

    async def watch_changes(
        self, page_token: str, channel_id: str, token: str, address: str
    ) -> dict[str, Any]:
        """Start a push channel. Returns Google's channel resource (resourceId, expiration)."""
        ...

    async def stop_channel(self, channel_id: str, resource_id: str) -> None: ...

    def iter_groups(self) -> AsyncIterator[dict[str, Any]]:
        """Directory groups of the domain; yields nothing where unsupported."""
        ...

    def iter_group_members(self, group_key: str) -> AsyncIterator[dict[str, Any]]: ...


# --- real client -------------------------------------------------------------------------------


def _error_reason(resp: httpx.Response) -> str | None:
    """Google's short reason code from an error body, if there is one."""
    try:
        body = resp.json()
        errors = body["error"]["errors"]
        reason = errors[0]["reason"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    return reason if isinstance(reason, str) else None


class HttpDriveClient:
    """Drive v3 + Admin SDK Directory over httpx with google-auth credentials."""

    def __init__(
        self,
        credentials: Credentials,
        *,
        admin_email: str | None = None,
        group_sync: bool = False,
        max_concurrency: int = 4,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_attempts: int = 5,
        base_delay: float = 0.5,
    ) -> None:
        self._credentials = credentials
        self._admin_email = admin_email
        self._group_sync = group_sync
        self._sem = asyncio.Semaphore(max_concurrency)
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(60.0))
        self._owns_http = http is None
        self._sleep = sleep
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._token_lock = asyncio.Lock()
        self._identity: str | None = None

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    # --- plumbing ------------------------------------------------------------------------------

    async def _bearer(self) -> str:
        async with self._token_lock:
            if not self._credentials.valid:
                # google-auth refresh is blocking I/O.
                await asyncio.to_thread(self._credentials.refresh, Request())
            return f"Bearer {self._credentials.token}"

    def _delay(self, attempt: int) -> float:
        return float(self._base_delay * (2**attempt) * random.uniform(0.5, 1.5))

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """One logical request with retries. Returns a 2xx response or raises ``DriveApiError``."""
        async with self._sem:
            for attempt in range(self._max_attempts):
                last = attempt == self._max_attempts - 1
                try:
                    resp = await self._http.request(
                        method,
                        url,
                        params=params,
                        json=json_body,
                        headers={"Authorization": await self._bearer()},
                    )
                except httpx.TransportError:
                    if last:
                        raise DriveApiError(0, "transport_error") from None
                    await self._sleep(self._delay(attempt))
                    continue
                if resp.is_success:
                    return resp
                reason = _error_reason(resp)
                retryable = (
                    resp.status_code == 429
                    or resp.status_code >= 500
                    or (resp.status_code == 403 and reason in RATE_LIMIT_REASONS)
                )
                if retryable and not last:
                    logger.warning(
                        "drive request retry status=%s reason=%s", resp.status_code, reason
                    )
                    await self._sleep(self._delay(attempt))
                    continue
                if resp.status_code == 404:
                    raise DriveNotFoundError(404, reason)
                if resp.status_code == 403 and reason not in RATE_LIMIT_REASONS:
                    raise DrivePermissionError(403, reason)
                raise DriveApiError(resp.status_code, reason)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _get_json(self, path: str, params: dict[str, Any], *, base: str = DRIVE_BASE) -> Any:
        resp = await self._send("GET", f"{base}{path}", params=params)
        return resp.json()

    @staticmethod
    def _drive_params(**extra: Any) -> dict[str, Any]:
        return {"supportsAllDrives": True, "includeItemsFromAllDrives": True, **extra}

    # --- DriveClient ---------------------------------------------------------------------------

    async def crawler_identity(self) -> str:
        if self._identity is None:
            if self._admin_email:
                self._identity = self._admin_email.lower()
            else:
                data = await self._get_json("/about", {"fields": "user(emailAddress)"})
                self._identity = str(data["user"]["emailAddress"]).lower()
        return self._identity

    async def get_start_page_token(self) -> str:
        data = await self._get_json(
            "/changes/startPageToken", self._drive_params(fields="startPageToken")
        )
        return str(data["startPageToken"])

    async def list_changes(self, page_token: str) -> ChangesResult:
        data = await self._get_json(
            "/changes",
            self._drive_params(
                pageToken=page_token,
                pageSize=500,
                includeRemoved=True,
                fields=f"nextPageToken,newStartPageToken,changes(fileId,removed,file({FILE_FIELDS}))",
            ),
        )
        return ChangesResult(
            changes=list(data.get("changes", [])),
            next_page_token=data.get("nextPageToken"),
            new_start_page_token=data.get("newStartPageToken"),
        )

    async def iter_files(self, drive_id: str | None = None) -> AsyncIterator[dict[str, Any]]:
        params = self._drive_params(
            q="trashed = false",
            pageSize=1000,
            fields=f"nextPageToken,files({FILE_FIELDS})",
        )
        if drive_id:
            params.update(corpora="drive", driveId=drive_id)
        else:
            params.update(corpora="allDrives")
        while True:
            data = await self._get_json("/files", params)
            for item in data.get("files", []):
                yield item
            token = data.get("nextPageToken")
            if not token:
                return
            params["pageToken"] = token

    async def get_file(self, file_id: str) -> dict[str, Any] | None:
        try:
            data = await self._get_json(f"/files/{file_id}", self._drive_params(fields=FILE_FIELDS))
        except DriveNotFoundError:
            return None
        return dict(data)

    async def export_file(self, file_id: str, mime_type: str) -> bytes:
        resp = await self._send(
            "GET", f"{DRIVE_BASE}/files/{file_id}/export", params={"mimeType": mime_type}
        )
        return resp.content

    async def download_file(self, file_id: str) -> bytes:
        resp = await self._send(
            "GET", f"{DRIVE_BASE}/files/{file_id}", params=self._drive_params(alt="media")
        )
        return resp.content

    async def list_permissions(self, file_id: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        params = self._drive_params(
            pageSize=100, fields=f"nextPageToken,permissions({PERMISSION_FIELDS})"
        )
        while True:
            data = await self._get_json(f"/files/{file_id}/permissions", params)
            out.extend(data.get("permissions", []))
            token = data.get("nextPageToken")
            if not token:
                return out
            params["pageToken"] = token

    async def watch_changes(
        self, page_token: str, channel_id: str, token: str, address: str
    ) -> dict[str, Any]:
        resp = await self._send(
            "POST",
            f"{DRIVE_BASE}/changes/watch",
            params=self._drive_params(pageToken=page_token, fields="id,resourceId,expiration"),
            json_body={"id": channel_id, "type": "web_hook", "address": address, "token": token},
        )
        return dict(resp.json())

    async def stop_channel(self, channel_id: str, resource_id: str) -> None:
        await self._send(
            "POST",
            f"{DRIVE_BASE}/channels/stop",
            json_body={"id": channel_id, "resourceId": resource_id},
        )

    async def iter_groups(self) -> AsyncIterator[dict[str, Any]]:
        if not (self._group_sync and self._admin_email and "@" in self._admin_email):
            return
        params: dict[str, Any] = {
            "domain": self._admin_email.rsplit("@", 1)[1],
            "maxResults": 200,
            "fields": "nextPageToken,groups(id,email)",
        }
        while True:
            data = await self._get_json("/groups", params, base=ADMIN_BASE)
            for group in data.get("groups", []):
                yield group
            token = data.get("nextPageToken")
            if not token:
                return
            params["pageToken"] = token

    async def iter_group_members(self, group_key: str) -> AsyncIterator[dict[str, Any]]:
        if not self._group_sync:
            return
        params: dict[str, Any] = {
            "maxResults": 200,
            "fields": "nextPageToken,members(email,type,status)",
        }
        while True:
            data = await self._get_json(f"/groups/{group_key}/members", params, base=ADMIN_BASE)
            for member in data.get("members", []):
                yield member
            token = data.get("nextPageToken")
            if not token:
                return
            params["pageToken"] = token


# --- fake client -------------------------------------------------------------------------------


def _bump_version(version: str) -> str:
    return str(int(version) + 1) if version.isdigit() else f"{version}.1"


class FakeDriveClient:
    """In-memory Drive over the demo manifest, with a real changes feed.

    The change log records ``(file_id, removed)``; like Google, a change reports the file's
    *current* state and the page token is an index into the log. With ``state_path`` set, state
    persists as JSON and is reloaded whenever the file's mtime changes, so a script in another
    process can mutate what the worker sees.

    The state records a fingerprint of the manifest it was built from. When the manifest changes
    (a new corpus version), the stale snapshot is dropped, but the change log is kept and every
    item is appended as a change, so stored cursors stay valid and the next poll picks the new
    layout up.
    """

    def __init__(self, manifest_path: Path, state_path: Path | None = None) -> None:
        self._manifest_path = manifest_path
        self._manifest = Manifest.load(manifest_path)
        self._fingerprint = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        self._state_path = state_path
        self._items: dict[str, ManifestItem] = {}
        # file_id -> (content, content mime type) overrides created by edit().
        self._contents: dict[str, tuple[bytes, str | None]] = {}
        self._log: list[tuple[str, bool]] = []
        self._mtime_ns: int | None = None
        self._reset_from_manifest()
        self._reload()

    # --- state ---------------------------------------------------------------------------------

    def _reset_from_manifest(self) -> None:
        self._items = {i.id: i.model_copy(deep=True) for i in self._manifest.items}
        self._contents = {}
        self._log = []

    def _reload(self) -> None:
        """Load the state file if it exists and changed since we last saw it."""
        if self._state_path is None:
            return
        try:
            mtime = self._state_path.stat().st_mtime_ns
        except FileNotFoundError:
            return
        if mtime == self._mtime_ns:
            return
        raw = json.loads(self._state_path.read_text())
        log = [(e["file_id"], bool(e["removed"])) for e in raw.get("log", [])]
        if raw.get("manifest_sha256") != self._fingerprint:
            stale_ids = {i["id"] for i in raw["items"]}
            self._reset_from_manifest()
            self._log = (
                log
                + [(fid, False) for fid in self._items]
                + [(fid, True) for fid in sorted(stale_ids - set(self._items))]
            )
            self._save()
            return
        self._items = {i["id"]: ManifestItem.model_validate(i) for i in raw["items"]}
        self._contents = {
            fid: (base64.b64decode(c["data"]), c.get("mime"))
            for fid, c in raw.get("contents", {}).items()
        }
        self._log = log
        self._mtime_ns = mtime

    def _save(self) -> None:
        if self._state_path is None:
            return
        raw = {
            "manifest_sha256": self._fingerprint,
            "items": [json.loads(i.model_dump_json()) for i in self._items.values()],
            "contents": {
                fid: {"data": base64.b64encode(data).decode(), "mime": mime}
                for fid, (data, mime) in self._contents.items()
            },
            "log": [{"file_id": fid, "removed": removed} for fid, removed in self._log],
        }
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._state_path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(raw, fh)
            os.replace(tmp, self._state_path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        self._mtime_ns = self._state_path.stat().st_mtime_ns

    def _item(self, file_id: str) -> ManifestItem:
        try:
            return self._items[file_id]
        except KeyError:
            raise KeyError(f"unknown file id {file_id!r}") from None

    def _commit(self, file_id: str, *, removed: bool = False) -> None:
        self._log.append((file_id, removed))
        self._save()

    # --- content -------------------------------------------------------------------------------

    def _content(self, item: ManifestItem) -> tuple[bytes, str | None] | None:
        if item.id in self._contents:
            return self._contents[item.id]
        if item.content_file is None:
            return None
        data = (self._manifest_path.parent / item.content_file).read_bytes()
        return data, item.content_mime_type

    def _file_dict(self, item: ManifestItem) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": item.id,
            "name": item.name,
            "mimeType": item.mime_type,
            "modifiedTime": item.modified_at.isoformat().replace("+00:00", "Z"),
            "version": item.version,
            "parents": list(item.parents),
            "webViewLink": f"https://fake.drive.local/{item.id}",
            "trashed": item.trashed,
        }
        if not item.is_folder and not is_native(item.mime_type):
            content = self._content(item)
            if content is not None:
                out["md5Checksum"] = hashlib.md5(content[0], usedforsecurity=False).hexdigest()
                out["size"] = str(len(content[0]))
        return out

    # --- mutation API (tests and scripts/demo_drive.py) ----------------------------------------

    def edit(self, file_id: str, content: bytes, content_mime_type: str | None = None) -> None:
        self._reload()
        item = self._item(file_id)
        self._contents[file_id] = (content, content_mime_type or item.content_mime_type)
        item.version = _bump_version(item.version)
        item.modified_at = datetime.now(UTC)
        self._commit(file_id)

    def share(self, file_id: str, permission: ManifestPermission) -> None:
        self._reload()
        self._item(file_id).permissions.append(permission)
        self._commit(file_id)

    def unshare(self, file_id: str, principal_email_or_domain: str | None, type: str) -> None:
        self._reload()
        item = self._item(file_id)
        target = principal_email_or_domain.lower() if principal_email_or_domain else None
        item.permissions = [
            p
            for p in item.permissions
            if not (p.type == type and ((p.email or p.domain or "").lower() or None) == target)
        ]
        self._commit(file_id)

    def trash(self, file_id: str) -> None:
        self._reload()
        self._item(file_id).trashed = True
        self._commit(file_id)

    def delete(self, file_id: str) -> None:
        self._reload()
        self._item(file_id)
        del self._items[file_id]
        self._contents.pop(file_id, None)
        self._commit(file_id, removed=True)

    def move(self, file_id: str, new_parent: str) -> None:
        self._reload()
        self._item(file_id).parents = [new_parent]
        self._commit(file_id)

    # --- DriveClient ---------------------------------------------------------------------------

    async def crawler_identity(self) -> str:
        return self._manifest.crawler_email.lower()

    async def get_start_page_token(self) -> str:
        self._reload()
        return str(len(self._log))

    async def list_changes(self, page_token: str) -> ChangesResult:
        self._reload()
        start = int(page_token)
        out: list[dict[str, Any]] = []
        for file_id, removed in self._log[start:]:
            item = self._items.get(file_id)
            if removed or item is None:
                out.append({"fileId": file_id, "removed": True})
            else:
                out.append({"fileId": file_id, "removed": False, "file": self._file_dict(item)})
        return ChangesResult(changes=out, new_start_page_token=str(len(self._log)))

    async def iter_files(self, drive_id: str | None = None) -> AsyncIterator[dict[str, Any]]:
        self._reload()
        for item in list(self._items.values()):
            if not item.trashed:
                yield self._file_dict(item)

    async def get_file(self, file_id: str) -> dict[str, Any] | None:
        self._reload()
        item = self._items.get(file_id)
        return self._file_dict(item) if item else None

    async def export_file(self, file_id: str, mime_type: str) -> bytes:
        self._reload()
        item = self._items.get(file_id)
        if item is None:
            raise DriveNotFoundError(404, "notFound")
        if not is_native(item.mime_type) or item.is_folder:
            raise DrivePermissionError(403, "fileNotExportable")
        content = self._content(item)
        if content is None:
            raise DriveApiError(400, "exportFailed")
        return content[0]

    async def download_file(self, file_id: str) -> bytes:
        self._reload()
        item = self._items.get(file_id)
        if item is None:
            raise DriveNotFoundError(404, "notFound")
        if is_native(item.mime_type) or item.mime_type == FOLDER_MIME:
            raise DrivePermissionError(403, "fileNotDownloadable")
        content = self._content(item)
        if content is None:
            raise DriveApiError(400, "noContent")
        return content[0]

    async def list_permissions(self, file_id: str) -> list[dict[str, Any]]:
        self._reload()
        item = self._items.get(file_id)
        if item is None:
            raise DriveNotFoundError(404, "notFound")
        if item.permissions_error == "forbidden":
            raise DrivePermissionError(403, "insufficientFilePermissions")
        out: list[dict[str, Any]] = []
        for n, perm in enumerate(item.permissions):
            entry: dict[str, Any] = {
                "id": f"perm-{n}",
                "type": perm.type,
                "role": perm.role,
                "deleted": False,
            }
            if perm.email:
                entry["emailAddress"] = perm.email
            if perm.domain:
                entry["domain"] = perm.domain
            if perm.type in ("domain", "anyone"):
                entry["allowFileDiscovery"] = perm.allow_file_discovery
            out.append(entry)
        return out

    async def watch_changes(
        self, page_token: str, channel_id: str, token: str, address: str
    ) -> dict[str, Any]:
        expires = datetime.now(UTC) + timedelta(hours=1)
        return {
            "id": channel_id,
            "resourceId": f"fake-resource-{channel_id}",
            "expiration": str(int(expires.timestamp() * 1000)),
        }

    async def stop_channel(self, channel_id: str, resource_id: str) -> None:
        return None

    async def iter_groups(self) -> AsyncIterator[dict[str, Any]]:
        for group in self._manifest.groups:
            yield {"id": f"fake-group-{group.email}", "email": group.email}

    async def iter_group_members(self, group_key: str) -> AsyncIterator[dict[str, Any]]:
        key = group_key.lower()
        for group in self._manifest.groups:
            if group.email.lower() == key:
                for member in group.members:
                    yield {
                        "email": member.email,
                        "type": member.type.upper(),
                        "status": "ACTIVE",
                    }
