"""Schemas for the user portal (Phase 7): the caller's own usage, access and connections.

Every ``/me/*`` route takes the user from the token only, so none of these carries a user id
the caller could choose. Nothing here ever holds a token or another user's data.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel


class MyDailyUsage(BaseModel):
    day: date
    messages: int
    llm_calls: int
    tool_calls: int
    prompt_tokens: int
    completion_tokens: int
    cost: float


class MyUsageSummary(BaseModel):
    days: int
    messages: int
    llm_calls: int
    tool_calls: int
    prompt_tokens: int
    completion_tokens: int
    cost: float
    # False when the LLM usage views are not configured (LLM calls, tokens and cost read 0).
    llm_available: bool


class ToolkitAccessOut(BaseModel):
    toolkit: str
    label: str
    access: Literal["none", "read", "write"]
    level: Literal["user", "org"]


class MyAccessOut(BaseModel):
    roles: list[str]
    departments: list[str]
    # Highest classification level the user can read, per source type, from the admin policies.
    levels: dict[str, str]
    toolkits: list[ToolkitAccessOut]


class ChannelOut(BaseModel):
    id: str
    label: str
    available: bool
    linked: bool
    linked_at: datetime | None = None
    # Public bot handle for a "Open in Telegram" button; None when it is not known (yet).
    bot_username: str | None = None


class ConnectionOut(BaseModel):
    provider: str
    label: str
    description: str
    level: Literal["user", "org"]
    status: Literal["connected", "not_connected", "error", "unavailable"]
    # Drive only: the Google account that was connected (the caller's own).
    account: str | None = None
    error: str | None = None


class ConnectStart(BaseModel):
    """``redirect_url`` is where the browser goes to authorize; None = connected right away
    (fake modes)."""

    provider: str
    redirect_url: str | None
    status: Literal["connected", "redirect"]


class OnboardingOut(BaseModel):
    onboarded_at: datetime
