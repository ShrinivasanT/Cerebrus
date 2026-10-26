"""Google Drive connector: maps Drive's API onto the generic ``Connector`` interface.

``credentials`` is a ``DriveClient`` (see ``build_drive_client``). The connector never parses
content; it fetches bytes (or an export) and reports skip reasons through ``SkipDocument``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cb_connectors.base import (
    AclResult,
    Change,
    ChangesPage,
    Connector,
    DocumentRef,
    FetchedContent,
    GroupMembership,
    SkipDocument,
    WebhookNotice,
)
from cb_connectors.google_drive.acl import map_permissions, partial_acl
from cb_connectors.google_drive.client import (
    DriveApiError,
    DriveClient,
    DriveNotFoundError,
    DrivePermissionError,
)
from cb_connectors.google_drive.export import content_plan, skip_reason
from cb_connectors.google_drive.webhook import verify_webhook
from cb_connectors.registry import registry

logger = logging.getLogger(__name__)

SOURCE_NAME = "google_drive"
DEFAULT_MAX_BYTES = 26_214_400
# Upper bound on change pages followed in one ``changes()`` call; the cursor stays valid beyond it.
MAX_CHANGE_PAGES = 200


class FolderRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    folder_id: str = Field(min_length=1)
    # Level names are only checked for being non-empty here; the control plane validates them
    # against ``control.classification_levels``.
    level: str = Field(min_length=1)

    @field_validator("folder_id", "level")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class GoogleDriveConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_level: str = Field(default="internal", min_length=1)
    folder_rules: list[FolderRule] = Field(default_factory=list)
    shared_drive_ids: list[str] = Field(default_factory=list)

    @field_validator("default_level")
    @classmethod
    def _level_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _to_ref(item: Mapping[str, Any]) -> DocumentRef:
    """Map a Drive file resource to a ``DocumentRef``."""
    mime = item.get("mimeType")
    version = item.get("md5Checksum") or item.get("version")
    size = item.get("size")
    return DocumentRef(
        source=SOURCE_NAME,
        external_id=str(item["id"]),
        title=item.get("name"),
        url=item.get("webViewLink"),
        mime_type=mime,
        modified_at=_parse_time(item.get("modifiedTime")),
        version=str(version) if version is not None else None,
        parents=tuple(item.get("parents") or ()),
        size_bytes=int(size) if size is not None else None,
        is_folder=mime == "application/vnd.google-apps.folder",
        trashed=bool(item.get("trashed", False)),
    )


class GoogleDriveConnector(Connector):
    name: ClassVar[str] = SOURCE_NAME
    config_model: ClassVar[type[BaseModel]] = GoogleDriveConfig

    def __init__(
        self,
        config: Mapping[str, Any] | None = None,
        credentials: Any = None,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        super().__init__(config, credentials)
        if not isinstance(self.config, GoogleDriveConfig):  # pragma: no cover - by config_model
            raise TypeError("unexpected config model")
        self._cfg: GoogleDriveConfig = self.config
        self.max_bytes = max_bytes

    @property
    def client(self) -> DriveClient:
        if self.credentials is None:
            raise RuntimeError("GoogleDriveConnector needs a DriveClient as credentials")
        client: DriveClient = self.credentials
        return client

    def _in_scope(self, file: Mapping[str, Any]) -> bool:
        """With ``shared_drive_ids`` set, only items of those drives belong to the source."""
        ids = self._cfg.shared_drive_ids
        return not ids or file.get("driveId") in ids

    # --- Connector -----------------------------------------------------------------------------

    async def start_cursor(self) -> str:
        return await self.client.get_start_page_token()

    async def backfill(self) -> AsyncIterator[DocumentRef]:
        # Metadata only is buffered, so folders can be yielded first (ancestry before files).
        refs: list[DocumentRef] = []
        drives: list[str | None] = [*self._cfg.shared_drive_ids] or [None]
        for drive_id in drives:
            async for item in self.client.iter_files(drive_id):
                refs.append(_to_ref(item))
        for ref in sorted(refs, key=lambda r: not r.is_folder):
            yield ref

    async def changes(self, cursor: str) -> ChangesPage:
        out: list[Change] = []
        token = cursor
        for _ in range(MAX_CHANGE_PAGES):
            page = await self.client.list_changes(token)
            for raw in page.changes:
                file_id = str(raw["fileId"])
                file = raw.get("file")
                if raw.get("removed") or not file:
                    out.append(Change(external_id=file_id, removed=True))
                elif self._in_scope(file):
                    out.append(Change(external_id=file_id, document=_to_ref(file)))
            if page.next_page_token:
                token = page.next_page_token
                continue
            return ChangesPage(changes=out, next_cursor=page.new_start_page_token or token)
        return ChangesPage(changes=out, next_cursor=token)

    async def get_document(self, external_id: str) -> DocumentRef | None:
        item = await self.client.get_file(external_id)
        return _to_ref(item) if item else None

    async def fetch(self, doc: DocumentRef) -> FetchedContent:
        reason = skip_reason(doc.mime_type)
        if reason is not None:
            raise SkipDocument(reason)
        plan = content_plan(doc.mime_type)
        if plan is None:  # pragma: no cover - skip_reason covers it
            raise SkipDocument("unsupported type")
        if doc.size_bytes is not None and doc.size_bytes > self.max_bytes:
            raise SkipDocument("file too large")
        try:
            if plan.method == "export":
                data = await self.client.export_file(doc.external_id, plan.mime_type)
            else:
                data = await self.client.download_file(doc.external_id)
        except DriveNotFoundError:
            raise SkipDocument("file not found") from None
        except DriveApiError as exc:
            # 4xx (export too large, not downloadable...) will not fix itself; 429/5xx propagate
            # so the job is retried.
            if 400 <= exc.status < 500 and exc.status != 429:
                label = "export failed" if plan.method == "export" else "download failed"
                raise SkipDocument(f"{label} (HTTP {exc.status})") from None
            raise
        if len(data) > self.max_bytes:
            raise SkipDocument("file too large")
        return FetchedContent(data=data, mime_type=plan.mime_type)

    async def sync_acl(self, doc: DocumentRef) -> AclResult:
        try:
            perms = await self.client.list_permissions(doc.external_id)
        except DrivePermissionError:
            # R2: cannot read the list, so store only the identity we crawl as, flagged partial.
            return partial_acl(await self.client.crawler_identity())
        return map_permissions(perms)

    async def sync_groups(self) -> AsyncIterator[GroupMembership]:
        async for group in self.client.iter_groups():
            group_id = str(group["email"]).lower()
            async for member in self.client.iter_group_members(group_id):
                email = member.get("email")
                member_type = {"USER": "user", "GROUP": "group"}.get(str(member.get("type")))
                # CUSTOMER (everyone in the domain) and unknown kinds are not expanded: narrower.
                if not email or member_type is None:
                    continue
                yield GroupMembership(
                    group_id=group_id,
                    member_type="group" if member_type == "group" else "user",
                    member_id=str(email).lower(),
                )

    @classmethod
    def verify_webhook(cls, headers: Mapping[str, str], secret: str) -> WebhookNotice | None:
        return verify_webhook(headers, secret)

    # --- push mode -----------------------------------------------------------------------------

    async def watch(
        self, cursor: str, channel_id: str, token: str, address: str
    ) -> tuple[str, datetime]:
        """Start a push channel for changes after ``cursor``: ``(resource_id, expires_at)``."""
        channel = await self.client.watch_changes(cursor, channel_id, token, address)
        expires = datetime.fromtimestamp(int(channel["expiration"]) / 1000, tz=UTC)
        return str(channel["resourceId"]), expires

    async def stop_watch(self, channel_id: str, resource_id: str) -> None:
        await self.client.stop_channel(channel_id, resource_id)


registry.register(GoogleDriveConnector)


class UserDrivesConnector(GoogleDriveConnector):
    """``google_drive_users`` (Phase 7): the Drives users connect themselves, feeding one shared
    source. The API is Google Drive's; the brain gives each call the ``DriveClient`` of one
    connected user (``brain.user_drives``), so a file is read with a token that can see it."""

    name: ClassVar[str] = "google_drive_users"


registry.register(UserDrivesConnector)
