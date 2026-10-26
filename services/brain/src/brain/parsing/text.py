"""Plain text, markdown, CSV and JSON parsers (all UTF-8 decoded)."""

from __future__ import annotations

import re

from brain.parsing.base import ParsedDocument, build_document

_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def parse_plain(data: bytes) -> ParsedDocument:
    """Plain text (also CSV and JSON) is one section."""
    return build_document([(None, decode(data))])


def parse_markdown(data: bytes) -> ParsedDocument:
    """Split on `#` headings, ignoring `#` lines inside fenced code blocks."""
    pairs: list[tuple[str | None, str]] = []
    heading: str | None = None
    lines: list[str] = []
    in_fence = False
    for line in decode(data).splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        match = None if in_fence else _HEADING.match(line)
        if match:
            pairs.append((heading, "\n".join(lines)))
            heading, lines = match.group(1), []
        else:
            lines.append(line)
    pairs.append((heading, "\n".join(lines)))
    return build_document(pairs)
