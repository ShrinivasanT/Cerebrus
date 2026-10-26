"""In-memory connector for tests. Records every call."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

from cb_connectors.base import (
    AclResult,
    Change,
    ChangesPage,
    Connector,
    DocumentRef,
    FetchedContent,
    GroupMembership,
    SkipDocument,
)


class FakeConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    default_level: str = "internal"


class FakeConnector(Connector):
    """Holds documents, contents, ACLs and a change log in memory.

    ``changes()`` treats the cursor as an index into ``change_log``.
    """

    name: ClassVar[str] = "fake"
    config_model: ClassVar[type[BaseModel]] = FakeConfig

    def __init__(self, config: Mapping[str, Any] | None = None, credentials: Any = None) -> None:
        super().__init__(config, credentials)
        self.documents: dict[str, DocumentRef] = {}
        self.contents: dict[str, FetchedContent] = {}
        self.acls: dict[str, AclResult] = {}
        self.groups: list[GroupMembership] = []
        self.change_log: list[Change] = []
        self.calls: list[tuple[str, Any]] = []

    # --- test helpers ------------------------------------------------------------------------

    def put(
        self,
        doc: DocumentRef,
        content: FetchedContent | None = None,
        acl: AclResult | None = None,
    ) -> None:
        """Add or replace a document and record a change."""
        self.documents[doc.external_id] = doc
        if content is not None:
            self.contents[doc.external_id] = content
        if acl is not None:
            self.acls[doc.external_id] = acl
        self.change_log.append(Change(external_id=doc.external_id, document=doc))

    def remove(self, external_id: str) -> None:
        self.documents.pop(external_id, None)
        self.contents.pop(external_id, None)
        self.acls.pop(external_id, None)
        self.change_log.append(Change(external_id=external_id, removed=True))

    # --- Connector ---------------------------------------------------------------------------

    async def start_cursor(self) -> str:
        self.calls.append(("start_cursor", None))
        return str(len(self.change_log))

    async def backfill(self) -> AsyncIterator[DocumentRef]:
        self.calls.append(("backfill", None))
        for doc in sorted(self.documents.values(), key=lambda d: (not d.is_folder, d.external_id)):
            yield doc

    async def changes(self, cursor: str) -> ChangesPage:
        self.calls.append(("changes", cursor))
        start = int(cursor)
        return ChangesPage(
            changes=list(self.change_log[start:]), next_cursor=str(len(self.change_log))
        )

    async def get_document(self, external_id: str) -> DocumentRef | None:
        self.calls.append(("get_document", external_id))
        return self.documents.get(external_id)

    async def fetch(self, doc: DocumentRef) -> FetchedContent:
        self.calls.append(("fetch", doc.external_id))
        content = self.contents.get(doc.external_id)
        if content is None:
            raise SkipDocument("no content")
        return content

    async def sync_acl(self, doc: DocumentRef) -> AclResult:
        self.calls.append(("sync_acl", doc.external_id))
        return self.acls.get(doc.external_id, AclResult())

    async def sync_groups(self) -> AsyncIterator[GroupMembership]:
        self.calls.append(("sync_groups", None))
        for membership in self.groups:
            yield membership
