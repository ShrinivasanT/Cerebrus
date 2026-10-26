"""Plain-text rendering of tool proposals, results and connection state for Telegram.

The proposal preview is what the user approves, so it shows EVERY argument. Nothing is hidden;
over-long values are shortened (and marked) before anything is dropped. Control and bidi
characters are removed so a value cannot disguise itself. Output is at most 4096 characters.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from agent.ports import (
    ACTION_FAILED_TEXT,
    CONNECT_PREFIX,
    ToolCall,
    ToolkitConnection,
    ToolResult,
)
from agent.tools.catalog import TOOLKIT_LABELS, is_write, toolkit_of

LIMIT = 4096
_ELLIPSIS = "…"
# Keeps \t and \n; drops other C0 controls, DEL, zero-width and bidi override characters.
_CONTROL_RE = re.compile("[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁠-⁤⁦-⁩﻿]")
_MAX_KEY = 60
_MAX_ITEMS = 10
_MAX_ERROR = 200
_MAX_FALLBACK = 1500
# (body limit, other-value limit): tried in order until the preview fits.
_BUDGETS = ((1500, 300), (600, 150), (200, 60), (80, 30))
_KNOWN_ORDER = (
    "to",
    "recipient_email",
    "cc",
    "bcc",
    "extra_recipients",
    "subject",
    "body",
    "owner",
    "repo",
    "title",
    "summary",
    "start",
    "start_datetime",
    "end",
    "end_datetime",
    "attendees",
)
_ID_KEYS = ("html_url", "htmlLink", "url", "webLink", "id", "number", "message_id", "draft_id")


def clean_text(text: str, limit: int = LIMIT) -> str:
    """Strip control characters and cut to ``limit`` characters."""
    out = _CONTROL_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n").strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + _ELLIPSIS


def _one_line(value: str, limit: int) -> str:
    line = " ".join(_CONTROL_RE.sub("", value).split())
    return line if len(line) <= limit else line[: limit - 1] + _ELLIPSIS


def _compact(value: Any, limit: int) -> str:
    if isinstance(value, str):
        return _one_line(value, limit)
    try:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        raw = str(value)
    return _one_line(raw, limit)


def _multiline(value: str, limit: int) -> str:
    text = _CONTROL_RE.sub("", value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"{_ELLIPSIS} (+{len(text) - limit} more characters)"


def _action_name(slug: str) -> str:
    toolkit = toolkit_of(slug)
    name = slug
    if toolkit and slug.lower().startswith(toolkit):
        name = slug[len(toolkit) :]
    return name.strip("_").replace("_", " ").lower() or slug


def _header(slug: str) -> str:
    toolkit = toolkit_of(slug)
    label = TOOLKIT_LABELS.get(toolkit or "")
    what = _action_name(slug) if label else _one_line(slug, 80)
    return "Approve this action? — " + (f"{label}: {what}" if label else what)


def _argument_lines(arguments: dict[str, Any], body_limit: int, other_limit: int) -> list[str]:
    known = [k for k in _KNOWN_ORDER if k in arguments]
    rest = [k for k in arguments if k not in _KNOWN_ORDER]
    lines: list[str] = []
    for key in [*known, *rest]:
        value = arguments[key]
        name = _one_line(str(key), _MAX_KEY)
        if key == "body" and isinstance(value, str):
            text = _multiline(value, body_limit)
            lines.append(f"{name}:\n{text}" if "\n" in text else f"{name}: {text}")
        else:
            lines.append(f"{name}: {_compact(value, other_limit)}")
    return lines


def render_proposal(call: ToolCall) -> str:
    """The approval preview: a header, then every argument (known fields first)."""
    header = _header(call.slug)
    if not call.arguments:
        return clean_text(f"{header}\n\n(no arguments)")
    text = header
    for body_limit, other_limit in _BUDGETS:
        lines = _argument_lines(call.arguments, body_limit, other_limit)
        text = header + "\n\n" + "\n".join(lines)
        if len(text) <= LIMIT:
            return text
    return clean_text(text)


# --- results ---------------------------------------------------------------------------------


def _find_items(data: Any, depth: int = 0) -> list[dict[str, Any]] | None:
    """The first list of dicts in ``data`` (descending through dict values)."""
    if isinstance(data, list):
        items = [x for x in data if isinstance(x, dict)]
        return items if items or not data else None
    if isinstance(data, dict) and depth < 4:
        for value in data.values():
            found = _find_items(value, depth + 1)
            if found is not None:
                return found
    return None


def _first(item: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("dateTime") or value.get("date")
        if value not in (None, ""):
            return _one_line(str(value), 120)
    return ""


def _item_line(slug: str, item: dict[str, Any]) -> str | None:
    if slug.startswith("GMAIL_"):
        parts = [
            _first(item, "from", "sender", "from_email"),
            _first(item, "subject"),
            _first(item, "date", "messageTimestamp", "internalDate"),
        ]
    elif slug.startswith("GOOGLECALENDAR_"):
        parts = [_first(item, "start", "start_time", "start_datetime"), _first(item, "summary")]
    elif slug.startswith("GITHUB_"):
        number, title = _first(item, "number"), _first(item, "title")
        if not title:
            return None
        state = _first(item, "state")
        line = (f"#{number} " if number else "") + title
        return line + (f" [{state}]" if state else "")
    else:
        return None
    parts = [p for p in parts if p]
    return " · ".join(parts) if parts else None


def _find_reference(data: Any, depth: int = 0) -> str:
    if isinstance(data, dict):
        for key in _ID_KEYS:
            value = data.get(key)
            if isinstance(value, str | int) and not isinstance(value, bool) and str(value):
                return _one_line(str(value), 200)
        if depth < 3:
            for value in data.values():
                if isinstance(value, dict):
                    found = _find_reference(value, depth + 1)
                    if found:
                        return found
    return ""


def render_result(call: ToolCall, result: ToolResult) -> str:
    """A compact reply for a tool result. Reads list items; writes say Done plus an id or url."""
    if not result.ok:
        error = _one_line(result.error or "", _MAX_ERROR)
        return clean_text(f"{ACTION_FAILED_TEXT} {error}" if error else ACTION_FAILED_TEXT)
    if is_write(call.slug):
        ref = _find_reference(result.data)
        return clean_text(f"Done. {ref}" if ref else "Done.")
    items = _find_items(result.data)
    if items is not None:
        if not items:
            return "No results."
        lines = [_item_line(call.slug, i) for i in items[:_MAX_ITEMS]]
        if all(line for line in lines):
            more = len(items) - _MAX_ITEMS
            tail = [f"… and {more} more"] if more > 0 else []
            return clean_text("\n".join([*(line for line in lines if line), *tail]))
    try:
        raw = json.dumps(result.data, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        raw = str(result.data)
    return clean_text(_one_line(raw, _MAX_FALLBACK))


def render_connect(toolkit: str) -> str:
    return CONNECT_PREFIX + TOOLKIT_LABELS.get(toolkit, toolkit)


def render_connections(conns: Sequence[ToolkitConnection]) -> str:
    if not conns:
        return "No services are enabled."
    lines = [
        f"{TOOLKIT_LABELS.get(c.toolkit, c.toolkit)}: "
        + ("connected" if c.connected else "not connected")
        for c in conns
    ]
    return "\n".join(lines)


__all__ = [
    "clean_text",
    "render_connect",
    "render_connections",
    "render_proposal",
    "render_result",
]
