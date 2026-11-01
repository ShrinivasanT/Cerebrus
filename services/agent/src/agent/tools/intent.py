"""Decides, without an LLM, which toolkits a message may need.

The planner call carries every offered tool's schema (thousands of tokens), so it only runs when
the message names something a toolkit handles. Everything else goes straight to document search,
which costs no chat-model call and answers "not found" for free when nothing matches.

A miss sends a tool question to documents; a false hit only costs one planner call, which can
still hand back to documents. Keep the word lists broad rather than clever.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Sequence

from agent.tools.catalog import GITHUB, GMAIL, GOOGLECALENDAR

_PATTERNS: dict[str, re.Pattern[str]] = {
    GMAIL: re.compile(
        r"\b(?:e-?mails?|g-?mail|inbox|mails?|unread|drafts?|repl(?:y|ies)|forward|"
        r"attachments?|send|sent|cc|bcc)\b",
        re.IGNORECASE,
    ),
    GOOGLECALENDAR: re.compile(
        r"\b(?:calendars?|meetings?|events?|schedul(?:e|ed|ing)|reschedule|appointments?|"
        r"invites?|invitations?|agenda|availability|busy|standups?)\b",
        re.IGNORECASE,
    ),
    GITHUB: re.compile(
        r"\b(?:git-?hub|repos?|repositor(?:y|ies)|pull requests?|prs?|issues?|bugs?)\b",
        re.IGNORECASE,
    ),
}


def match_toolkits(text: str, available: Sequence[str]) -> list[str]:
    """The available toolkits the text mentions, in ``available`` order."""
    return [tk for tk in available if (p := _PATTERNS.get(tk)) is not None and p.search(text)]


class RecentToolkits:
    """Which toolkits each conversation used last, so a follow-up without keywords ("and the
    second one?") goes back to the same tools. Toolkit names only, never message content; kept
    in memory, so a restart forgets it (the follow-up then goes to documents)."""

    def __init__(self, ttl_seconds: float = 600.0, max_entries: int = 10_000) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._entries: dict[tuple[str, str], tuple[float, tuple[str, ...]]] = {}

    def get(self, channel: str, conversation_ref: str) -> tuple[str, ...]:
        entry = self._entries.get((channel, conversation_ref))
        if entry is None:
            return ()
        if time.monotonic() - entry[0] >= self._ttl:
            del self._entries[(channel, conversation_ref)]
            return ()
        return entry[1]

    def set(self, channel: str, conversation_ref: str, toolkits: Iterable[str]) -> None:
        names = tuple(dict.fromkeys(toolkits))
        if not names:
            self.forget(channel, conversation_ref)
            return
        if len(self._entries) >= self._max:
            self._entries.clear()
        self._entries[(channel, conversation_ref)] = (time.monotonic(), names)

    def forget(self, channel: str, conversation_ref: str) -> None:
        self._entries.pop((channel, conversation_ref), None)


__all__ = ["RecentToolkits", "match_toolkits"]
