"""Shared parsing types and text normalization."""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import BaseModel


class Section(BaseModel):
    """A run of text under an optional heading (page, sheet, slide, markdown section...)."""

    heading: str | None
    text: str


class ParsedDocument(BaseModel):
    sections: list[Section]


class UnsupportedType(Exception):
    """The mime type has no parser. The message is a short safe reason."""


class ParseError(Exception):
    """The input could not be parsed. The message is the error type only, never content."""


_SPACES = re.compile(r"[^\S\n]+")
_BLANKS = re.compile(r"\n{3,}")


def normalize(text: str) -> str:
    """Strip NULs (Postgres text rejects them) and tidy whitespace, keeping paragraph breaks."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANKS.sub("\n\n", "\n".join(lines)).strip()


def make_section(heading: str | None, text: str) -> Section | None:
    """Build a normalized section, or None when it has no text."""
    body = normalize(text)
    if not body:
        return None
    head = normalize(heading).replace("\n", " ") if heading else None
    return Section(heading=head or None, text=body)


def build_document(pairs: Sequence[tuple[str | None, str]]) -> ParsedDocument:
    """Normalize (heading, text) pairs and drop the empty ones."""
    sections = [s for h, t in pairs if (s := make_section(h, t)) is not None]
    return ParsedDocument(sections=sections)
