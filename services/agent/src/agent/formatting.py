"""Telegram-safe plain-text reply: body plus a Sources list built from verified chunks only."""

from __future__ import annotations

import re
from collections.abc import Sequence

from agent.ports import RetrievedChunk

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_TITLE = 120
_ELLIPSIS = "…"


def _clean(text: str) -> str:
    return _CONTROL_RE.sub("", text)


def _one_line(text: str, limit: int) -> str:
    line = " ".join(_clean(text).split())
    return line if len(line) <= limit else line[: limit - 1] + _ELLIPSIS


def _source_lines(cited: Sequence[RetrievedChunk]) -> list[str]:
    lines: list[str] = []
    seen: set[object] = set()
    for chunk in cited:
        if chunk.document_id in seen:
            continue
        seen.add(chunk.document_id)
        label = _one_line(chunk.title or chunk.external_id, _MAX_TITLE)
        entry = f"[{len(seen)}] {label}"
        url = (chunk.url or "").strip()
        if url.lower().startswith(("http://", "https://")) and not any(c.isspace() for c in url):
            entry += f"\n{_clean(url)}"
        lines.append(entry)
    return lines


def format_reply(text: str, cited: Sequence[RetrievedChunk], limit: int = 4096) -> str:
    """``body`` + ``\\n\\nSources:\\n[1] title\\nurl`` per document. Never longer than ``limit``."""
    body = _clean(text).strip()
    lines = _source_lines(cited)
    if not lines:
        return body[:limit]
    header = "\n\nSources:\n"
    # Drop trailing sources until at least a little body fits next to them.
    while lines and len(header) + len("\n".join(lines)) > limit - 20:
        lines.pop()
    if not lines:
        return body[:limit]
    sources = header + "\n".join(lines)
    room = limit - len(sources)
    if len(body) > room:
        body = body[: room - 1].rstrip() + _ELLIPSIS
    return body + sources
