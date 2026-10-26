from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uuid

from _fakes_graph import make_chunk

from agent.citations import apply_citations, extract_markers


def test_extract_markers_forms() -> None:
    assert extract_markers("a [1] b [2, 3] c [4][5] [x] [] [ 6 ]") == [1, 2, 3, 4, 5, 6]


def test_out_of_range_and_zero_removed() -> None:
    a = make_chunk()
    text, cited = apply_citations("Yes [1] but [0] and [2] and [99].", [a], {a.chunk_id})
    assert text == "Yes [1] but and and."
    assert cited == [a]


def test_disallowed_chunk_removed() -> None:
    a, b = make_chunk(), make_chunk()
    text, cited = apply_citations("One [1]. Two [2].", [a, b], {b.chunk_id})
    assert text == "One. Two [1]."
    assert cited == [b]


def test_no_allowed_markers() -> None:
    a = make_chunk()
    text, cited = apply_citations("Claim [1].", [a], set())
    assert cited == []
    assert "[" not in text


def test_renumber_by_first_appearance_and_group() -> None:
    a, b, c = make_chunk(), make_chunk(), make_chunk()
    allowed = {a.chunk_id, b.chunk_id, c.chunk_id}
    text, cited = apply_citations("X [3]. Y [1, 3][2].", [a, b, c], allowed)
    assert text == "X [1]. Y [2][1][3]."
    assert cited == [c, a, b]


def test_same_document_shares_number() -> None:
    doc = uuid.uuid4()
    a = make_chunk(document_id=doc)
    b = make_chunk(document_id=doc)
    c = make_chunk()
    text, cited = apply_citations(
        "A [1] B [2] C [3]", [a, b, c], {a.chunk_id, b.chunk_id, c.chunk_id}
    )
    assert text == "A [1] B [1] C [2]"
    assert cited == [a, c]


def test_group_with_partial_survivors() -> None:
    a, b = make_chunk(), make_chunk()
    text, cited = apply_citations("Z [1, 2, 7]", [a, b], {a.chunk_id})
    assert text == "Z [1]"
    assert cited == [a]


def test_markers_cannot_reference_history() -> None:
    # Only this turn's chunks are indexable; a history-style marker beyond them is dropped.
    a = make_chunk()
    text, cited = apply_citations("Earlier said [5] and now [1]", [a], {a.chunk_id})
    assert text == "Earlier said and now [1]"
    assert cited == [a]
