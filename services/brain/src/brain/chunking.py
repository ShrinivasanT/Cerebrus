"""Structure-respecting, deterministic chunker.

Paragraphs are packed within a section up to `target_tokens`; oversized paragraphs are split on
sentences, then on characters. Each chunk starts with a context line "title, chevron, heading"
and carries ~`overlap_tokens` of the previous chunk's tail (same section only).
"""

from __future__ import annotations

import math
import re

from pydantic import BaseModel

from brain.parsing import ParsedDocument

_CHARS_PER_TOKEN = 4
_PARAGRAPH_SPLIT = re.compile(r"\n\s*\n")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_SENTENCE_END = re.compile(r"[.!?]\s+")
_TITLE_SEP = " \u203a "  # single right-pointing angle quotation mark
_PARA_SEP = "\n\n"
_SENT_SEP = " "


class ChunkText(BaseModel):
    ordinal: int
    text: str
    token_count: int


def estimate_tokens(text: str) -> int:
    """Cheap token estimate: ceil(len/4), at least 1 for non-empty text."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / _CHARS_PER_TOKEN))


def _prefix(title: str | None, heading: str | None) -> str:
    parts = [p for p in (title, heading) if p]
    return f"{_TITLE_SEP.join(parts)}\n\n" if parts else ""


def _units(text: str, budget: int) -> list[tuple[str, str]]:
    """Split a section into (separator-before, piece) units, each at most `budget` chars."""
    units: list[tuple[str, str]] = []
    for para in _PARAGRAPH_SPLIT.split(text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= budget:
            units.append((_PARA_SEP, para))
            continue
        sep = _PARA_SEP
        for sentence in _SENTENCE_SPLIT.split(para):
            if not sentence:
                continue
            for start in range(0, len(sentence), budget):
                units.append((sep, sentence[start : start + budget]))
                sep = _SENT_SEP if start + budget >= len(sentence) else ""
    return units


def _tail(text: str, max_chars: int) -> str:
    """The last <= max_chars of `text`, starting on a sentence or word boundary."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    window = text[-max_chars:]
    # Window starts mid-word unless the preceding char is whitespace.
    if text[-max_chars - 1].isspace():
        return window.lstrip()
    match = _SENTENCE_END.search(window)
    if match:
        return window[match.end() :]
    space = re.search(r"\s+", window)
    return window[space.end() :] if space else ""


def chunk_document(
    title: str | None,
    doc: ParsedDocument,
    *,
    target_tokens: int = 500,
    overlap_tokens: int = 50,
) -> list[ChunkText]:
    """Chunk `doc` into ordered, non-empty `ChunkText`s."""
    if target_tokens <= overlap_tokens:
        raise ValueError("target_tokens must be greater than overlap_tokens")
    if overlap_tokens < 0:
        raise ValueError("overlap_tokens must be non-negative")
    target_chars = target_tokens * _CHARS_PER_TOKEN
    overlap_chars = overlap_tokens * _CHARS_PER_TOKEN

    bodies: list[str] = []
    for section in doc.sections:
        prefix = _prefix(title, section.heading)
        # Keep room for the context line, but never shrink the body below half the target.
        budget = max(target_chars - len(prefix), target_chars // 2, 1)
        prefixed: list[str] = []
        current = ""
        for sep, unit in _units(section.text, budget):
            if current and len(current) + len(sep) + len(unit) > budget:
                prefixed.append(prefix + current)
                room = budget - len(unit) - len(sep)
                overlap = _tail(current, min(overlap_chars, room))
                current = overlap
            current = f"{current}{sep}{unit}" if current else unit
        if current.strip():
            prefixed.append(prefix + current)
        bodies.extend(prefixed)

    return [
        ChunkText(ordinal=i, text=text, token_count=estimate_tokens(text))
        for i, text in enumerate(bodies)
    ]
