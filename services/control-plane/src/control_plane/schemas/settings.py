"""Dashboard settings schemas. Secret values never appear in any response."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

SettingSource = Literal["db", "env", "default", "unset"]


class SettingPut(BaseModel):
    """Body of ``PUT /admin/settings/{key}``. The value is validated by the registry."""

    model_config = ConfigDict(extra="forbid")

    value: Any


class SettingView(BaseModel):
    """One registry key as the dashboard shows it.

    ``source`` says where the effective value comes from: ``db`` (stored), ``env`` (the control
    plane's own environment), ``default`` (registry default) or ``unset``. Secrets: ``value`` is
    always null; ``is_set`` says whether a value exists and ``hint`` is the ``mask`` of a stored
    one (null for an env fallback).
    """

    key: str
    group: str
    type: str
    label: str
    help: str
    choices: list[str]
    min: int | None
    max: int | None
    secret: bool
    services: list[str]
    warning: str
    source: SettingSource
    value: Any
    is_set: bool
    hint: str | None
    updated_at: datetime | None
    updated_by: uuid.UUID | None


class SettingsOut(BaseModel):
    revision: int
    items: list[SettingView]
