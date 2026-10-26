"""The tool allowlist (frozen in wave 0). Nothing outside it is ever offered or executed.

Read vs write is decided here, not by Composio's tags: reads run at once, every write waits for
the user's approval. Slugs are Composio's (toolkit versions can rename them; check on upgrade).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

GMAIL = "gmail"
GOOGLECALENDAR = "googlecalendar"
GITHUB = "github"

TOOLKIT_LABELS: dict[str, str] = {
    GMAIL: "Gmail",
    GOOGLECALENDAR: "Google Calendar",
    GITHUB: "GitHub",
}


@dataclass(frozen=True)
class CatalogEntry:
    slug: str
    toolkit: str
    write: bool


CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry("GMAIL_FETCH_EMAILS", GMAIL, write=False),
    CatalogEntry("GMAIL_SEND_EMAIL", GMAIL, write=True),
    CatalogEntry("GMAIL_CREATE_EMAIL_DRAFT", GMAIL, write=True),
    CatalogEntry("GOOGLECALENDAR_EVENTS_LIST", GOOGLECALENDAR, write=False),
    CatalogEntry("GOOGLECALENDAR_FIND_EVENT", GOOGLECALENDAR, write=False),
    CatalogEntry("GOOGLECALENDAR_CREATE_EVENT", GOOGLECALENDAR, write=True),
    CatalogEntry("GITHUB_LIST_REPOSITORY_ISSUES", GITHUB, write=False),
    CatalogEntry("GITHUB_LIST_PULL_REQUESTS", GITHUB, write=False),
    CatalogEntry("GITHUB_CREATE_AN_ISSUE", GITHUB, write=True),
)

_BY_SLUG = {e.slug: e for e in CATALOG}
ALL_TOOLKITS: tuple[str, ...] = (GMAIL, GOOGLECALENDAR, GITHUB)


def entry(slug: str) -> CatalogEntry | None:
    return _BY_SLUG.get(slug)


def is_known(slug: str) -> bool:
    return slug in _BY_SLUG


def is_write(slug: str) -> bool:
    """Unknown slugs count as writes, so a mistake fails towards asking."""
    e = _BY_SLUG.get(slug)
    return e is None or e.write


def toolkit_of(slug: str) -> str | None:
    e = _BY_SLUG.get(slug)
    return e.toolkit if e else None


def slugs_for(toolkits: Sequence[str]) -> list[str]:
    """Catalog slugs of these toolkits, in catalog order."""
    wanted = set(toolkits)
    return [e.slug for e in CATALOG if e.toolkit in wanted]


def parse_toolkits(value: str) -> list[str]:
    """``COMPOSIO_TOOLKITS``: comma-separated; unknown names raise ValueError."""
    names = [v.strip().lower() for v in value.split(",") if v.strip()]
    unknown = [n for n in names if n not in TOOLKIT_LABELS]
    if unknown:
        raise ValueError(f"unknown toolkits: {', '.join(unknown)}")
    return list(dict.fromkeys(names))


__all__ = [
    "ALL_TOOLKITS",
    "CATALOG",
    "GITHUB",
    "GMAIL",
    "GOOGLECALENDAR",
    "TOOLKIT_LABELS",
    "CatalogEntry",
    "entry",
    "is_known",
    "is_write",
    "parse_toolkits",
    "slugs_for",
    "toolkit_of",
]
