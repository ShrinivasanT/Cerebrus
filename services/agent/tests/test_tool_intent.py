"""The keyword tool router and the per-conversation follow-up memory."""

from __future__ import annotations

import pytest

from agent.tools import intent
from agent.tools.catalog import ALL_TOOLKITS, GITHUB, GMAIL, GOOGLECALENDAR
from agent.tools.intent import RecentToolkits, match_toolkits


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Any unread emails from Priya?", [GMAIL]),
        ("check my inbox", [GMAIL]),
        ("draft a reply to the vendor", [GMAIL]),
        ("What meetings do I have tomorrow?", [GOOGLECALENDAR]),
        ("what's on my calendar today", [GOOGLECALENDAR]),
        ("schedule a call with Sam at 3pm", [GOOGLECALENDAR]),
        ("list open PRs in the api repo", [GITHUB]),
        ("file an issue: login page is broken", [GITHUB]),
        ("Any pull requests waiting on me on GitHub?", [GITHUB]),
        ("email the team the meeting notes", [GMAIL, GOOGLECALENDAR]),
    ],
)
def test_matches_the_toolkits_named(text: str, expected: list[str]) -> None:
    assert match_toolkits(text, ALL_TOOLKITS) == expected


@pytest.mark.parametrize(
    "text",
    [
        "What is our leave policy?",
        "What is on the Q3 roadmap?",  # "what is on" alone is not a calendar question
        "who owns the onboarding doc",
        "summarise the Q3 strategy",
        "prepress, reprocessing, emailed",  # no partial-word matches
        "",
    ],
)
def test_document_questions_need_no_tools(text: str) -> None:
    assert match_toolkits(text, ALL_TOOLKITS) == []


def test_only_available_toolkits_in_their_order() -> None:
    text = "github issues and my email"
    assert match_toolkits(text, [GITHUB, GMAIL]) == [GITHUB, GMAIL]
    assert match_toolkits(text, [GMAIL]) == [GMAIL]
    assert match_toolkits(text, []) == []


def test_recent_toolkits_round_trip_and_forget() -> None:
    recent = RecentToolkits()
    assert recent.get("telegram", "1") == ()
    recent.set("telegram", "1", [GMAIL, GMAIL])
    assert recent.get("telegram", "1") == (GMAIL,)
    assert recent.get("telegram", "2") == ()  # per conversation
    recent.set("telegram", "1", [])  # empty forgets
    assert recent.get("telegram", "1") == ()
    recent.set("telegram", "1", [GITHUB])
    recent.forget("telegram", "1")
    assert recent.get("telegram", "1") == ()


def test_recent_toolkits_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(intent.time, "monotonic", lambda: now[0])
    recent = RecentToolkits(ttl_seconds=60)
    recent.set("telegram", "1", [GMAIL])
    now[0] += 59
    assert recent.get("telegram", "1") == (GMAIL,)
    now[0] += 1
    assert recent.get("telegram", "1") == ()


def test_recent_toolkits_are_bounded() -> None:
    recent = RecentToolkits(max_entries=2)
    recent.set("telegram", "1", [GMAIL])
    recent.set("telegram", "2", [GMAIL])
    recent.set("telegram", "3", [GITHUB])
    assert recent.get("telegram", "3") == (GITHUB,)
    assert recent.get("telegram", "1") == ()
