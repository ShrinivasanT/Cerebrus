"""Connector ABC and the data types it exchanges with the brain.

A connector owns the source API (listing, change feed, download, permissions). The brain owns
persistence: it calls these primitives and decides what to store. Reconciliation is a brain job
built on ``backfill()``.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping
from datetime import datetime
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

PrincipalType = Literal["user", "group", "domain", "anyone"]


class DocumentRef(BaseModel):
    """Snapshot of one item's source metadata (a file or a folder)."""

    model_config = ConfigDict(frozen=True)

    source: str
    external_id: str
    title: str | None = None
    url: str | None = None
    mime_type: str | None = None
    modified_at: datetime | None = None
    # Changes whenever the content may have changed (Drive: version / md5Checksum).
    version: str | None = None
    parents: tuple[str, ...] = ()
    size_bytes: int | None = None
    is_folder: bool = False
    trashed: bool = False


class AclEntry(BaseModel):
    """One read grant on a document, in the source's own permission model.

    ``principal_id`` is a lower-cased email (user/group), a lower-cased domain (domain), or None
    (anyone). Every role grants read; ``role`` is kept for audit only.
    """

    model_config = ConfigDict(frozen=True)

    principal_type: PrincipalType
    principal_id: str | None
    role: str = "reader"


class AclResult(BaseModel):
    entries: list[AclEntry] = Field(default_factory=list)
    # True when the full permission list could not be read and only a narrower set is returned
    # (R2: when unsure, narrow).
    partial: bool = False


class Change(BaseModel):
    external_id: str
    removed: bool = False
    document: DocumentRef | None = None


class ChangesPage(BaseModel):
    changes: list[Change] = Field(default_factory=list)
    # Cursor to pass to the next ``changes()`` call; store it only after the changes are handled.
    next_cursor: str


class FetchedContent(BaseModel):
    data: bytes
    # The mime type of ``data`` (for native formats, the export format, not the source type).
    mime_type: str


class GroupMembership(BaseModel):
    group_id: str
    member_type: Literal["user", "group"]
    member_id: str


class WebhookNotice(BaseModel):
    """A verified push notification. The receiver only uses it to trigger a change poll."""

    source_id: uuid.UUID
    channel_id: str
    message_number: int
    state: str


class SkipDocument(Exception):
    """Raised by ``fetch`` when a document cannot be indexed (unsupported, too large, gone).

    The message is a short, safe reason stored on the document; it never contains content.
    """


class EmptyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Connector(ABC):
    """A data source plug-in. Instances are created only for enabled sources."""

    name: ClassVar[str]
    config_model: ClassVar[type[BaseModel]] = EmptyConfig

    def __init__(self, config: Mapping[str, Any] | None = None, credentials: Any = None) -> None:
        self.config: BaseModel = self.config_model.model_validate(dict(config or {}))
        self.credentials = credentials

    @abstractmethod
    async def start_cursor(self) -> str:
        """A change-feed cursor for "now". Take it before a backfill so nothing is missed."""

    @abstractmethod
    def backfill(self) -> AsyncIterator[DocumentRef]:
        """Enumerate every live item, folders included (implement as an async generator)."""

    @abstractmethod
    async def changes(self, cursor: str) -> ChangesPage:
        """One page of changes since ``cursor``."""

    @abstractmethod
    async def get_document(self, external_id: str) -> DocumentRef | None:
        """Current metadata of one item, or None if it no longer exists or is not visible."""

    @abstractmethod
    async def fetch(self, doc: DocumentRef) -> FetchedContent:
        """Download (or export) the content. Raise ``SkipDocument`` if it cannot be indexed."""

    @abstractmethod
    async def sync_acl(self, doc: DocumentRef) -> AclResult:
        """The document's current read grants."""

    async def sync_groups(self) -> AsyncIterator[GroupMembership]:
        """Group memberships from the source directory. Default: none."""
        return
        yield  # pragma: no cover - makes this an async generator

    @classmethod
    def verify_webhook(cls, headers: Mapping[str, str], secret: str) -> WebhookNotice | None:
        """Verify a push notification. Return None if it is invalid or unsupported."""
        return None
