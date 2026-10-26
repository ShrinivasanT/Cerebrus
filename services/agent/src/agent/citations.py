"""Citation markers: parse ``[n]`` and keep only the ones that point at verified chunks.

Markers index the chunks retrieved this turn (1-based). Anything else (out of range, a chunk
the user may not see, a number copied from history) is removed from the text.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from uuid import UUID

from agent.ports import RetrievedChunk

_GROUP_RE = re.compile(r"\[\s*(\d{1,6}(?:\s*,\s*\d{1,6})*)\s*\]")


def extract_markers(text: str) -> list[int]:
    """Every marker number in order of appearance (``[1, 2]`` and ``[1][2]`` both count)."""
    return [int(n) for m in _GROUP_RE.finditer(text) for n in re.findall(r"\d+", m.group(1))]


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)
    text = re.sub(r"(?<=\S)[ \t]{2,}", " ", text)
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def apply_citations(
    text: str, chunks: Sequence[RetrievedChunk], allowed: set[UUID]
) -> tuple[str, list[RetrievedChunk]]:
    """Drop markers that are out of range or whose chunk is not in ``allowed``; renumber the
    survivors 1..k by first appearance. Chunks of the same document share one number, so the
    returned list has one chunk per document (the first one cited), index i = marker i+1."""
    cited: list[RetrievedChunk] = []
    number_by_doc: dict[UUID, int] = {}

    def number_for(n: int) -> int | None:
        if not 1 <= n <= len(chunks):
            return None
        chunk = chunks[n - 1]
        if chunk.chunk_id not in allowed:
            return None
        existing = number_by_doc.get(chunk.document_id)
        if existing is not None:
            return existing
        cited.append(chunk)
        number_by_doc[chunk.document_id] = len(cited)
        return len(cited)

    def replace(match: re.Match[str]) -> str:
        kept: list[int] = []
        for raw in re.findall(r"\d+", match.group(1)):
            new = number_for(int(raw))
            if new is not None and new not in kept:
                kept.append(new)
        return "".join(f"[{k}]" for k in kept)

    return _tidy(_GROUP_RE.sub(replace, text)), cited
