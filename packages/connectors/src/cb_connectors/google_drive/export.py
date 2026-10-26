"""Which Drive items can be indexed, and how their content is obtained.

Google-native types have no bytes of their own and must be exported; everything else is
downloaded with ``alt=media``. The connector never parses; it only picks the format.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

NATIVE_PREFIX = "application/vnd.google-apps."

DOC_MIME = "application/vnd.google-apps.document"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
SLIDES_MIME = "application/vnd.google-apps.presentation"

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Native type -> mime type to export it as. Sheets go out as xlsx so every sheet is parsed.
EXPORT_FORMATS: dict[str, str] = {
    DOC_MIME: "text/markdown",
    SHEET_MIME: XLSX_MIME,
    SLIDES_MIME: "text/plain",
}

# Native types that are never indexed, with the reason stored on the document.
_UNSUPPORTED_NATIVE: dict[str, str] = {
    "application/vnd.google-apps.folder": "folder",
    "application/vnd.google-apps.shortcut": "shortcut",
    "application/vnd.google-apps.form": "unsupported type: Google Form",
    "application/vnd.google-apps.site": "unsupported type: Google Site",
    "application/vnd.google-apps.drawing": "unsupported type: Google Drawing",
    "application/vnd.google-apps.map": "unsupported type: Google My Map",
}

_UNSUPPORTED_PREFIXES: tuple[str, ...] = ("image/", "video/", "audio/")


@dataclass(frozen=True, slots=True)
class ContentPlan:
    """How to get a file's content: ``export`` (native) or ``download`` (``alt=media``)."""

    method: Literal["export", "download"]
    # Mime type of the bytes that come back (the export format, or the file's own type).
    mime_type: str


def is_native(mime_type: str | None) -> bool:
    return bool(mime_type) and (mime_type or "").startswith(NATIVE_PREFIX)


def skip_reason(mime_type: str | None) -> str | None:
    """A short safe reason why this type cannot be indexed, or None if it can be tried."""
    if not mime_type:
        return "unknown type"
    if mime_type in _UNSUPPORTED_NATIVE:
        return _UNSUPPORTED_NATIVE[mime_type]
    if is_native(mime_type) and mime_type not in EXPORT_FORMATS:
        return "unsupported Google file type"
    if mime_type.startswith(_UNSUPPORTED_PREFIXES):
        return f"unsupported type: {mime_type.split('/', 1)[0]}"
    return None


def content_plan(mime_type: str | None) -> ContentPlan | None:
    """The plan for a supported type; None when ``skip_reason`` would return a reason."""
    if skip_reason(mime_type) is not None or mime_type is None:
        return None
    if mime_type in EXPORT_FORMATS:
        return ContentPlan("export", EXPORT_FORMATS[mime_type])
    return ContentPlan("download", mime_type)
