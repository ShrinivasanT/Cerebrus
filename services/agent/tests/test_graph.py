from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uuid

from _fakes_graph import FakeBrain, ScriptedAnswerer, make_chunk

from agent.answer import FakeAnswerer
from agent.graph import answer_question, build_graph
from agent.ports import (
    NOT_FOUND_TEXT,
    UNAVAILABLE_TEXT,
    AgentResult,
    Answerer,
    HistoryTurn,
)

USER = uuid.uuid4()


async def run(
    brain: FakeBrain,
    answerer: Answerer,
    question: str = "refunds?",
    history: list[HistoryTurn] | None = None,
    user: uuid.UUID | None = USER,
) -> AgentResult:
    graph = build_graph(brain, answerer, search_limit=5)
    return await answer_question(graph, user_id=user, question=question, history=history or [])


async def test_happy_path_with_sources() -> None:
    a = make_chunk("Refunds take 14 days.", title="Policy", url="https://x.test/p")
    b = make_chunk("Other.", title="Other")
    brain = FakeBrain([a, b])
    res = await run(brain, ScriptedAnswerer("Refunds take 14 days [2][1]."))
    assert res.outcome == "answered"
    assert res.cited_chunk_ids == [b.chunk_id, a.chunk_id]
    assert res.text.startswith("Refunds take 14 days [1][2].")
    assert "Sources:\n[1] Other\nhttps://example.test/d\n[2] Policy\nhttps://x.test/p" in res.text
    assert brain.search_calls == [(USER, "refunds?", 5)]
    assert len(res.text) <= 4096


async def test_fake_answerer_end_to_end() -> None:
    a = make_chunk("Refunds are processed within 14 days.", title="Policy")
    res = await run(FakeBrain([a]), FakeAnswerer())
    assert res.outcome == "answered"
    assert res.cited_chunk_ids == [a.chunk_id]


async def test_zero_chunks_not_found_without_answerer() -> None:
    answerer = ScriptedAnswerer("x [1]")
    res = await run(FakeBrain([]), answerer)
    assert res.outcome == "not_found"
    assert res.text == NOT_FOUND_TEXT
    assert answerer.calls == []


async def test_empty_vs_forbidden_identical() -> None:
    empty = await run(FakeBrain([]), ScriptedAnswerer("a [1]"))
    forbidden = await run(FakeBrain([make_chunk()], allowed=set()), ScriptedAnswerer("a [1]"))
    assert empty.text.encode() == forbidden.text.encode() == NOT_FOUND_TEXT.encode()
    assert empty == forbidden


async def test_no_markers_not_found() -> None:
    brain = FakeBrain([make_chunk()])
    res = await run(brain, ScriptedAnswerer("Plain answer without cites."))
    assert res.outcome == "not_found"
    assert res.text == NOT_FOUND_TEXT
    assert "Sources" not in res.text
    assert res.cited_chunk_ids == []


async def test_only_out_of_range_markers_not_found() -> None:
    brain = FakeBrain([make_chunk()])
    res = await run(brain, ScriptedAnswerer("Claim [7]."))
    assert res.text == NOT_FOUND_TEXT
    assert brain.verify_calls == []


async def test_unverified_markers_removed_and_sources_only_verified() -> None:
    a, b = make_chunk(title="A"), make_chunk(title="B")
    brain = FakeBrain([a, b], allowed={b.chunk_id})
    res = await run(brain, ScriptedAnswerer("One [1]. Two [2]."))
    assert res.outcome == "answered"
    assert res.cited_chunk_ids == [b.chunk_id]
    assert "[1] B" in res.text
    assert "A" not in res.text.split("Sources:")[1]
    assert res.text.startswith("One. Two [1].")


async def test_verify_only_this_turns_chunk_ids() -> None:
    a = make_chunk()
    brain = FakeBrain([a])
    hist_id = uuid.uuid4()
    history = [
        HistoryTurn(role="user", text="q"),
        HistoryTurn(role="assistant", text="a [1]", cited_chunk_ids=[hist_id]),
    ]
    brain.allowed.add(hist_id)
    await run(brain, ScriptedAnswerer("Yes [1] and [2]."), history=history)
    assert brain.verify_calls[0][1] == [hist_id]  # history check
    assert brain.verify_calls[1][1] == [a.chunk_id]  # citation check: this turn only


async def test_markers_cannot_reference_history() -> None:
    a = make_chunk()
    hist_id = uuid.uuid4()
    brain = FakeBrain([a], allowed={a.chunk_id, hist_id})
    history = [
        HistoryTurn(role="user", text="q"),
        HistoryTurn(role="assistant", text="a", cited_chunk_ids=[hist_id]),
    ]
    res = await run(brain, ScriptedAnswerer("From before [2]."), history=history)
    assert res.outcome == "not_found"


async def test_search_unavailable() -> None:
    answerer = ScriptedAnswerer("x [1]")
    res = await run(FakeBrain([make_chunk()], search_raises=True), answerer)
    assert res.outcome == "unavailable"
    assert res.text == UNAVAILABLE_TEXT
    assert answerer.calls == []


async def test_verify_unavailable_in_citation_step() -> None:
    class Brain(FakeBrain):
        async def verify(self, user_id: uuid.UUID | None, chunk_ids):  # type: ignore[no-untyped-def,override]
            await super().verify(user_id, chunk_ids)
            from agent.ports import BrainUnavailableError

            raise BrainUnavailableError("x")

    res = await run(Brain([make_chunk()]), ScriptedAnswerer("a [1]"))
    assert res.outcome == "unavailable"
    assert res.text == UNAVAILABLE_TEXT


async def test_answerer_raises_not_found() -> None:
    res = await run(FakeBrain([make_chunk()]), ScriptedAnswerer(raises=True))
    assert res.outcome == "not_found"
    assert res.text == NOT_FOUND_TEXT


async def test_filter_history_drops_unverified_pairs() -> None:
    good, bad = uuid.uuid4(), uuid.uuid4()
    history = [
        HistoryTurn(role="user", text="u1"),
        HistoryTurn(role="assistant", text="a1", cited_chunk_ids=[good]),
        HistoryTurn(role="user", text="u2"),
        HistoryTurn(role="assistant", text="a2", cited_chunk_ids=[good, bad]),
        HistoryTurn(role="user", text="u3"),
        HistoryTurn(role="assistant", text="a3"),
    ]
    brain = FakeBrain([make_chunk()], allowed={good})
    answerer = ScriptedAnswerer("x [1]")
    await run(brain, answerer, history=history)
    seen = [t.text for t in answerer.calls[0][1]]
    assert seen == ["u1", "a1", "u3", "a3"]
    assert brain.verify_calls[0][1] == [good, bad]


async def test_filter_history_fails_closed() -> None:
    hid = uuid.uuid4()
    history = [
        HistoryTurn(role="user", text="u1"),
        HistoryTurn(role="assistant", text="a1", cited_chunk_ids=[hid]),
    ]
    a = make_chunk()

    class Brain(FakeBrain):
        async def verify(self, user_id, chunk_ids):  # type: ignore[no-untyped-def,override]
            if hid in chunk_ids:
                from agent.ports import BrainUnavailableError

                raise BrainUnavailableError("x")
            return await super().verify(user_id, chunk_ids)

    answerer = ScriptedAnswerer("ok [1]")
    res = await run(Brain([a]), answerer, history=history)
    assert answerer.calls[0][1] == []
    assert res.outcome == "answered"


async def test_anonymous_user_passed_through() -> None:
    brain = FakeBrain([make_chunk()])
    await run(brain, ScriptedAnswerer("a [1]"), user=None)
    assert brain.search_calls[0][0] is None
    assert brain.verify_calls[0][0] is None


async def test_duplicate_hits_deduped_and_limited() -> None:
    a = make_chunk()
    many = [make_chunk() for _ in range(9)]
    answerer = ScriptedAnswerer("a [1]")
    await run(FakeBrain([a, a, *many]), answerer)
    given = answerer.calls[0][2]
    assert len(given) == 5
    assert len({c.chunk_id for c in given}) == 5


def test_no_langsmith_env_set() -> None:
    import os

    import agent.graph  # noqa: F401

    assert not any(k.startswith(("LANGCHAIN_", "LANGSMITH_")) for k in os.environ)
