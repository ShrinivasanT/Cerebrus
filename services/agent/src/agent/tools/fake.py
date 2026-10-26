"""Fake tool gateway (default, tests, smoke): fictional data, instant connect, writes logged.

Nothing here talks to Composio. Reads return fixed, obviously made-up records. A write returns a
fake id and url and is appended (slug and user only, never the arguments) to ``executed`` and,
when a path is given, to a JSONL file that the smoke test counts.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent.ports import (
    ToolCall,
    ToolError,
    ToolkitConnection,
    ToolNotConnectedError,
    ToolResult,
    ToolSpec,
)
from agent.tools.catalog import CATALOG, CatalogEntry, entry

_DESCRIPTIONS: dict[str, str] = {
    "GMAIL_FETCH_EMAILS": "List recent emails in the user's inbox.",
    "GMAIL_SEND_EMAIL": "Send an email from the user's account.",
    "GMAIL_CREATE_EMAIL_DRAFT": "Create an email draft in the user's account.",
    "GOOGLECALENDAR_EVENTS_LIST": "List upcoming events on the user's calendar.",
    "GOOGLECALENDAR_FIND_EVENT": "Find calendar events matching a text query.",
    "GOOGLECALENDAR_CREATE_EVENT": "Create an event on the user's calendar.",
    "GITHUB_LIST_REPOSITORY_ISSUES": "List issues of a GitHub repository.",
    "GITHUB_LIST_PULL_REQUESTS": "List pull requests of a GitHub repository.",
    "GITHUB_CREATE_AN_ISSUE": "Create an issue in a GitHub repository.",
}


def _schema(properties: dict[str, str], required: Sequence[str] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {name: {"type": kind} for name, kind in properties.items()},
        "required": list(required),
    }


_REPO = {"owner": "string", "repo": "string"}
_SCHEMAS: dict[str, dict[str, Any]] = {
    "GMAIL_FETCH_EMAILS": _schema({"query": "string", "max_results": "integer"}),
    "GMAIL_SEND_EMAIL": _schema(
        {"recipient_email": "string", "subject": "string", "body": "string"},
        ["recipient_email", "body"],
    ),
    "GMAIL_CREATE_EMAIL_DRAFT": _schema(
        {"recipient_email": "string", "subject": "string", "body": "string"},
        ["recipient_email", "body"],
    ),
    "GOOGLECALENDAR_EVENTS_LIST": _schema({"calendarId": "string", "timeMin": "string"}),
    "GOOGLECALENDAR_FIND_EVENT": _schema({"query": "string"}, ["query"]),
    "GOOGLECALENDAR_CREATE_EVENT": _schema(
        {"summary": "string", "start_datetime": "string", "end_datetime": "string"},
        ["summary", "start_datetime"],
    ),
    "GITHUB_LIST_REPOSITORY_ISSUES": _schema(_REPO, ["owner", "repo"]),
    "GITHUB_LIST_PULL_REQUESTS": _schema(_REPO, ["owner", "repo"]),
    "GITHUB_CREATE_AN_ISSUE": _schema(
        {**_REPO, "title": "string", "body": "string"}, ["owner", "repo", "title"]
    ),
}

_READ_DATA: dict[str, dict[str, Any]] = {
    "GMAIL_FETCH_EMAILS": {
        "messages": [
            {
                "id": f"fake-mail-{n}",
                "from": f"sender{n}@example.invalid",
                "subject": subject,
                "date": f"2030-01-0{n}",
            }
            for n, subject in enumerate(
                ("Fictional lunch plans", "Imaginary invoice 0001", "Pretend newsletter"), 1
            )
        ]
    },
    "GOOGLECALENDAR_EVENTS_LIST": {
        "items": [
            {"id": "fake-event-1", "start": "2030-01-10T09:00:00Z", "summary": "Fictional standup"},
            {"id": "fake-event-2", "start": "2030-01-11T14:00:00Z", "summary": "Imaginary review"},
        ]
    },
    "GOOGLECALENDAR_FIND_EVENT": {
        "items": [
            {"id": "fake-event-1", "start": "2030-01-10T09:00:00Z", "summary": "Fictional standup"}
        ]
    },
    "GITHUB_LIST_REPOSITORY_ISSUES": {
        "issues": [
            {"number": 1, "title": "Fictional bug in the demo", "state": "open"},
            {"number": 2, "title": "Imaginary feature request", "state": "open"},
        ]
    },
    "GITHUB_LIST_PULL_REQUESTS": {
        "pull_requests": [{"number": 7, "title": "Pretend refactor of the demo", "state": "open"}]
    },
}


def _write_data(slug: str) -> dict[str, Any]:
    ref = uuid.uuid4().hex[:12]
    return {"id": f"fake-{ref}", "url": f"https://example.invalid/fake/{slug.lower()}/{ref}"}


class FakeToolGateway:
    def __init__(self, toolkits: Sequence[str], *, log_path: Path | None = None) -> None:
        self._toolkits = tuple(dict.fromkeys(toolkits))
        self._log_path = log_path
        self.connected: set[tuple[uuid.UUID, str]] = set()
        self.executed: list[dict[str, str]] = []
        self.fail_next_execute: Exception | None = None

    def connect_now(self, user_id: uuid.UUID, toolkit: str) -> None:
        self.connected.add((user_id, toolkit))

    def _entries(self, toolkits: Sequence[str]) -> list[CatalogEntry]:
        wanted = set(toolkits) & set(self._toolkits)
        return [e for e in CATALOG if e.toolkit in wanted]

    async def tools(self, user_id: uuid.UUID, toolkits: Sequence[str]) -> list[ToolSpec]:
        return [
            ToolSpec(
                slug=e.slug,
                toolkit=e.toolkit,
                write=e.write,
                description=_DESCRIPTIONS[e.slug],
                parameters=_SCHEMAS[e.slug],
            )
            for e in self._entries(toolkits)
        ]

    async def execute(self, user_id: uuid.UUID, call: ToolCall) -> ToolResult:
        found = entry(call.slug)
        if found is None or found.toolkit not in self._toolkits:
            raise ToolError("unknown tool")
        if (user_id, found.toolkit) not in self.connected:
            raise ToolNotConnectedError(found.toolkit)
        if self.fail_next_execute is not None:
            failure, self.fail_next_execute = self.fail_next_execute, None
            raise failure
        if not found.write:
            return ToolResult(ok=True, data=_READ_DATA[found.slug])
        record = {
            "ts": datetime.now(UTC).isoformat(),
            "user_id": str(user_id),
            "slug": found.slug,
        }
        self.executed.append(record)
        if self._log_path is not None:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        return ToolResult(ok=True, data=_write_data(found.slug))

    async def connect(
        self, user_id: uuid.UUID, toolkit: str, *, callback_url: str | None = None
    ) -> str | None:
        if toolkit not in self._toolkits:
            raise ToolError("toolkit not enabled")
        self.connect_now(user_id, toolkit)
        return None

    async def connections(
        self, user_id: uuid.UUID, toolkits: Sequence[str]
    ) -> list[ToolkitConnection]:
        return [
            ToolkitConnection(toolkit=tk, connected=(user_id, tk) in self.connected)
            for tk in dict.fromkeys(toolkits)
            if tk in self._toolkits
        ]

    async def disconnect(self, user_id: uuid.UUID, toolkit: str) -> bool:
        if (user_id, toolkit) not in self.connected:
            return False
        self.connected.discard((user_id, toolkit))
        return True


__all__ = ["FakeToolGateway"]
