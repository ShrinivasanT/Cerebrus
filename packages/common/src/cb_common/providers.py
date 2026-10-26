"""Providers a user (or the admin, for the org) connects in the dashboard (Phase 7).

The level decides whose account a provider acts as: ``user`` providers use each user's own
account (personal context); ``org`` providers use one shared account the admin connects, and
tool policies decide who may use it. Moving a provider between levels is a one-line change here.

``kind`` says who holds the connection: ``drive`` = the control plane (Google OAuth web flow,
token in the vault); ``composio`` = the agent (one Composio entity per user, or ``org``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Level = Literal["user", "org"]
Kind = Literal["drive", "composio"]

GOOGLE_DRIVE = "google_drive"
GMAIL = "gmail"
GOOGLECALENDAR = "googlecalendar"
GITHUB = "github"


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    level: Level
    kind: Kind
    # Composio toolkit slug (composio providers only).
    toolkit: str | None = None
    description: str = ""


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        GOOGLE_DRIVE,
        "Google Drive",
        "user",
        "drive",
        description="Your files are indexed into the company brain; the Drive sharing decides "
        "who can find each one.",
    ),
    Provider(
        GMAIL,
        "Gmail",
        "user",
        "composio",
        toolkit="gmail",
        description="Lets the assistant read and draft mail in your account.",
    ),
    Provider(
        GOOGLECALENDAR,
        "Google Calendar",
        "user",
        "composio",
        toolkit="googlecalendar",
        description="Lets the assistant look at and add events on your calendar.",
    ),
    Provider(
        GITHUB,
        "GitHub",
        "org",
        "composio",
        toolkit="github",
        description="One shared account; tool policies decide who may read or write.",
    ),
)

BY_ID: dict[str, Provider] = {p.id: p for p in PROVIDERS}
PROVIDER_IDS: tuple[str, ...] = tuple(BY_ID)


def get(provider_id: str) -> Provider | None:
    return BY_ID.get(provider_id)


def user_level() -> list[Provider]:
    return [p for p in PROVIDERS if p.level == "user"]


def org_level() -> list[Provider]:
    return [p for p in PROVIDERS if p.level == "org"]


def org_toolkits() -> frozenset[str]:
    """Composio toolkits that run as the shared org account."""
    return frozenset(p.toolkit for p in PROVIDERS if p.level == "org" and p.toolkit)


__all__ = [
    "BY_ID",
    "GITHUB",
    "GMAIL",
    "GOOGLECALENDAR",
    "GOOGLE_DRIVE",
    "PROVIDERS",
    "PROVIDER_IDS",
    "Kind",
    "Level",
    "Provider",
    "get",
    "org_level",
    "org_toolkits",
    "user_level",
]
