"""A SpanRecorder that keeps every span in memory, for asserting names, nesting and attrs."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from cb_common.spans import clean_attrs, current_span_id, new_span_id


@dataclass
class Rec:
    name: str
    span_id: str
    parent_id: str | None
    user_id: uuid.UUID | None
    attrs: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class _Handle:
    def __init__(self, rec: Rec) -> None:
        self._rec = rec

    def set(self, **attrs: Any) -> None:
        self._rec.attrs.update(clean_attrs(attrs))

    def fail(self, error: str) -> None:
        self._rec.error = error
        self._rec.attrs["error"] = error


class RecordingSpans:
    def __init__(self) -> None:
        self.spans: list[Rec] = []

    @asynccontextmanager
    async def span(
        self, name: str, *, user_id: uuid.UUID | None = None, **attrs: Any
    ) -> AsyncIterator[_Handle]:
        rec = Rec(name, new_span_id(), current_span_id.get(), user_id, clean_attrs(attrs))
        self.spans.append(rec)
        token = current_span_id.set(rec.span_id)
        try:
            yield _Handle(rec)
        except BaseException as exc:
            rec.error = rec.error or type(exc).__name__
            raise
        finally:
            current_span_id.reset(token)

    def named(self, name: str) -> list[Rec]:
        return [s for s in self.spans if s.name == name]

    def one(self, name: str) -> Rec:
        (found,) = self.named(name)
        return found
