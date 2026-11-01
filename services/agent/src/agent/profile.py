"""Questions about the asking user themself ("what is my role?"), answered from their profile.

Documents rarely say who the user is, so these questions would otherwise end in "not found".
The reply is rendered from the profile, with no LLM call and nothing to cite. Matching is on
the whole question, so "what does my department's policy say about leave?" still goes to the
documents.
"""

from __future__ import annotations

import re

from agent.ports import UserProfile

_FIELDS = (
    r"(?:roles?|departments?|dept|teams?|e-?mail(?: address)?|name|profile|access(?: level)?|"
    r"permissions?)"
)
_SELF_RE = re.compile(
    r"(?:"
    rf"(?:what|which)(?:'s| is| are)? my {_FIELDS}(?: here| at work| in the company)?"
    rf"|(?:what|which) {_FIELDS} (?:do i have|am i in|am i part of|do i belong to|am i)"
    rf"|(?:tell me|show me|show) (?:about me|my {_FIELDS})"
    rf"|my {_FIELDS}"
    r"|who am i"
    r")",
    re.IGNORECASE,
)
_TRIM_RE = re.compile(r"^[\s,.!?]*(?:hey|hi|hello|please|so)?[\s,]*|[\s,.!?]*(?:please)?[\s.!?]*$")


def is_about_self(question: str) -> bool:
    """True when the whole question asks about the user's own role, department, team or
    account (a leading greeting and trailing punctuation aside)."""
    return _SELF_RE.fullmatch(_TRIM_RE.sub("", question)) is not None


def render_profile(profile: UserProfile) -> str:
    """Plain text for Telegram."""
    who = f"{profile.name} ({profile.email})" if profile.name else profile.email
    roles = ", ".join(profile.roles) or "none assigned"
    departments = ", ".join(profile.departments) or "none assigned"
    return f"You are {who}.\nRoles: {roles}\nDepartments: {departments}"


__all__ = ["is_about_self", "render_profile"]
