"""In-test fakes for the graph tests (owned by track A)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from agent.ports import (
    BrainUnavailableError,
    Draft,
    ExecuteRead,
    HistoryTurn,
    PlanOutcome,
    RetrievedChunk,
    ToolCall,
    ToolNotConnectedError,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
)


def make_chunk(
    text: str = "Alpha policy text.",
    *,
    title: str | None = "Doc",
    url: str | None = "https://example.test/d",
    document_id: uuid.UUID | None = None,
    external_id: str = "ext",
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        document_id=document_id or uuid.uuid4(),
        external_id=external_id,
        title=title,
        url=url,
        source_type="drive",
        level="public",
        text=text,
        score=0.5,
    )


class FakeBrain:
    def __init__(
        self,
        hits: list[RetrievedChunk] | None = None,
        allowed: set[uuid.UUID] | None = None,
        *,
        search_raises: bool = False,
        verify_raises: bool = False,
    ) -> None:
        self.hits = hits or []
        self.allowed: set[uuid.UUID] = (
            {c.chunk_id for c in self.hits} if allowed is None else allowed
        )
        self.search_raises = search_raises
        self.verify_raises = verify_raises
        self.search_calls: list[tuple[uuid.UUID | None, str, int]] = []
        self.verify_calls: list[tuple[uuid.UUID | None, list[uuid.UUID]]] = []

    async def search(
        self, user_id: uuid.UUID | None, query: str, limit: int
    ) -> list[RetrievedChunk]:
        self.search_calls.append((user_id, query, limit))
        if self.search_raises:
            raise BrainUnavailableError("down")
        return list(self.hits)

    async def verify(
        self, user_id: uuid.UUID | None, chunk_ids: Sequence[uuid.UUID]
    ) -> set[uuid.UUID]:
        self.verify_calls.append((user_id, list(chunk_ids)))
        if self.verify_raises:
            raise BrainUnavailableError("down")
        if not chunk_ids:
            return set()
        return {c for c in chunk_ids if c in self.allowed}


class ScriptedAnswerer:
    def __init__(self, text: str = "", *, raises: bool = False) -> None:
        self.text = text
        self.raises = raises
        self.user_ids: list[uuid.UUID | None] = []
        self.calls: list[tuple[str, list[HistoryTurn], list[RetrievedChunk]]] = []

    async def answer(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        chunks: Sequence[RetrievedChunk],
        user_id: uuid.UUID | None = None,
    ) -> Draft:
        self.user_ids.append(user_id)
        self.calls.append((question, list(history), list(chunks)))
        if self.raises:
            raise RuntimeError("boom")
        return Draft(text=self.text)


def make_spec(slug: str, toolkit: str, *, write: bool) -> ToolSpec:
    return ToolSpec(
        slug=slug,
        toolkit=toolkit,
        write=write,
        description=f"{slug} description",
        parameters={"type": "object", "properties": {}},
    )


READ_SPEC = make_spec("GITHUB_LIST_PULL_REQUESTS", "github", write=False)
READ_SPEC_2 = make_spec("GMAIL_FETCH_EMAILS", "gmail", write=False)
WRITE_SPEC = make_spec("GITHUB_CREATE_AN_ISSUE", "github", write=True)
SPECS = [READ_SPEC, READ_SPEC_2, WRITE_SPEC]


class FakeGateway:
    """Records executes; ``raises`` maps slug -> exception to raise."""

    def __init__(
        self,
        results: dict[str, ToolResult] | None = None,
        raises: dict[str, Exception] | None = None,
    ) -> None:
        self.results = results or {}
        self.raises = raises or {}
        self.executed: list[tuple[uuid.UUID, ToolCall]] = []

    async def tools(self, user_id: uuid.UUID, toolkits: Sequence[str]) -> list[ToolSpec]:
        return list(SPECS)

    async def execute(self, user_id: uuid.UUID, call: ToolCall) -> ToolResult:
        self.executed.append((user_id, call))
        if call.slug in self.raises:
            raise self.raises[call.slug]
        return self.results.get(call.slug, ToolResult(ok=True, data=[]))

    async def connect(self, user_id: uuid.UUID, toolkit: str) -> str | None:
        return None

    async def connections(self, user_id: uuid.UUID, toolkits: Sequence[str]) -> list:  # type: ignore[type-arg]
        return []

    async def disconnect(self, user_id: uuid.UUID, toolkit: str) -> bool:
        return False


class ScriptedPlanner:
    """Calls ``script(execute_read)`` and returns its outcome (or raises ``raises``)."""

    def __init__(
        self,
        outcome: PlanOutcome | None = None,
        *,
        reads: list[ToolCall] | None = None,
        raises: bool = False,
    ) -> None:
        self.outcome = outcome or PlanOutcome(kind="docs")
        self.reads = reads or []
        self.raises = raises
        self.read_results: list[ToolResult] = []
        self.calls = 0
        self.user_ids: list[uuid.UUID | None] = []
        self.tools_seen: list[ToolSpec] = []

    async def plan(
        self,
        question: str,
        history: Sequence[HistoryTurn],
        tools: Sequence[ToolSpec],
        execute_read: ExecuteRead,
        user_id: uuid.UUID | None = None,
    ) -> PlanOutcome:
        self.calls += 1
        self.user_ids.append(user_id)
        self.tools_seen = list(tools)
        if self.raises:
            raise RuntimeError("boom")
        for call in self.reads:
            self.read_results.append(await execute_read(call))
        return self.outcome


__all__ = [
    "READ_SPEC",
    "READ_SPEC_2",
    "SPECS",
    "WRITE_SPEC",
    "FakeBrain",
    "FakeGateway",
    "ScriptedAnswerer",
    "ScriptedPlanner",
    "ToolNotConnectedError",
    "ToolUnavailableError",
    "make_chunk",
    "make_spec",
]
