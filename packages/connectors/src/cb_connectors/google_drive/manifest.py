"""Schema of the fake Drive corpus (``infra/demo/drive/manifest.json``).

The fake Drive client loads this file; content files are resolved relative to the manifest.
Mime types are real Drive mime types. For Google-native types (``application/vnd.google-apps.*``)
``content_file`` holds what an export would return and ``content_mime_type`` is that export
format; for binary files it is the file itself and its own mime type.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FOLDER_MIME = "application/vnd.google-apps.folder"


class ManifestPermission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["user", "group", "domain", "anyone"]
    email: str | None = None  # user / group
    domain: str | None = None  # domain
    role: str = "reader"
    allow_file_discovery: bool = True  # domain / anyone only; False = link-only


class ManifestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    mime_type: str
    parents: list[str] = Field(default_factory=list)
    version: str = "1"
    modified_at: datetime
    permissions: list[ManifestPermission] = Field(default_factory=list)
    content_file: str | None = None  # relative to the manifest directory
    content_mime_type: str | None = None
    trashed: bool = False
    # Simulate permissions.list failing for the crawling identity (insufficient rights).
    permissions_error: Literal["forbidden"] | None = None

    @property
    def is_folder(self) -> bool:
        return self.mime_type == FOLDER_MIME


class ManifestMember(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["user", "group"]
    email: str


class ManifestGroup(BaseModel):
    """A directory group, served by the fake client's group-sync API (nesting allowed)."""

    model_config = ConfigDict(extra="forbid")

    email: str
    members: list[ManifestMember] = Field(default_factory=list)


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str
    # The identity the fake client "crawls as" (used for partial ACLs).
    crawler_email: str
    items: list[ManifestItem]
    groups: list[ManifestGroup] = Field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> Manifest:
        return cls.model_validate_json(path.read_text())
