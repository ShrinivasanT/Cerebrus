"""Source schemas and the config-level helpers used to validate and diff source configs.

A source config holds no secrets (credentials live in the vault / mounted files), but the
helpers below only ever look at classification levels and folder ids.
"""

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator


def _clean_name(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


class SourceCreate(BaseModel):
    type: str = Field(min_length=1, max_length=100)
    name: str = Field(max_length=200)
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = False

    _name = field_validator("name")(_clean_name)


class SourcePatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    config: dict[str, Any] | None = None
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str | None) -> str | None:
        return None if value is None else _clean_name(value)


class SyncStateOut(BaseModel):
    """Progress counters only. The change-feed cursor is internal and never returned."""

    last_backfill_at: datetime | None
    last_poll_at: datetime | None
    last_reconcile_at: datetime | None
    last_group_sync_at: datetime | None
    documents_indexed: int
    documents_failed: int
    last_error: str | None
    updated_at: datetime


class SourceOut(BaseModel):
    id: uuid.UUID
    type: str
    name: str
    config: dict[str, Any]
    enabled: bool
    created_at: datetime
    sync: SyncStateOut | None = None
    # Documents per status (pending, indexed, skipped, failed, deleted) from
    # brain.source_document_counts(); statuses with no documents are absent.
    document_counts: dict[str, int] = Field(default_factory=dict)


class QueuedOut(BaseModel):
    queued: str


def folder_rules(config: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The ``folder_rules`` entries that are objects (anything else is ignored)."""
    rules = config.get("folder_rules")
    if not isinstance(rules, list):
        return []
    return [r for r in rules if isinstance(r, Mapping)]


def config_levels(config: Mapping[str, Any]) -> set[str]:
    """Every classification level name a config refers to: ``default_level`` plus the level of
    each folder rule. Non-string values are returned stringified so they fail the lookup."""
    levels: set[str] = set()
    if "default_level" in config:
        levels.add(str(config["default_level"]))
    for rule in folder_rules(config):
        if "level" in rule:
            levels.add(str(rule["level"]))
    return levels


def classification_changed(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """True if ``default_level`` or ``folder_rules`` differ (rule order is significant)."""

    def view(cfg: Mapping[str, Any]) -> tuple[Any, list[tuple[Any, Any]]]:
        return cfg.get("default_level"), [
            (r.get("folder_id"), r.get("level")) for r in folder_rules(cfg)
        ]

    return view(old) != view(new)
