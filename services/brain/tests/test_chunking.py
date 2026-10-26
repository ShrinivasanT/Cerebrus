"""Chunker tests."""

from __future__ import annotations

import itertools

import pytest

from brain.chunking import chunk_document, estimate_tokens
from brain.parsing import ParsedDocument, Section


def doc(*sections: tuple[str | None, str]) -> ParsedDocument:
    return ParsedDocument(sections=[Section(heading=h, text=t) for h, t in sections])


def sentences(n: int) -> str:
    return " ".join(f"Sentence number {i} says something useful." for i in range(n))


def test_estimate_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_empty_doc() -> None:
    assert chunk_document("T", ParsedDocument(sections=[])) == []
    assert chunk_document("T", doc((None, "   "))) == []


def test_prefix_variants() -> None:
    assert chunk_document("T", doc(("H", "body")))[0].text == "T \u203a H\n\nbody"
    assert chunk_document("T", doc((None, "body")))[0].text == "T\n\nbody"
    assert chunk_document(None, doc(("H", "body")))[0].text == "H\n\nbody"
    assert chunk_document(None, doc((None, "body")))[0].text == "body"


def test_token_count_counts_full_text() -> None:
    chunk = chunk_document("Title", doc(("H", "x" * 40)))[0]
    assert chunk.token_count == estimate_tokens(chunk.text)
    assert chunk.token_count > 10


def test_small_paragraphs_pack_into_one_chunk() -> None:
    chunks = chunk_document("T", doc(("H", "one\n\ntwo\n\nthree")))
    assert len(chunks) == 1
    assert chunks[0].text.endswith("one\n\ntwo\n\nthree")


def test_sections_never_share_chunks() -> None:
    chunks = chunk_document("T", doc(("A", "aaa"), ("B", "bbb")))
    assert [c.text for c in chunks] == ["T \u203a A\n\naaa", "T \u203a B\n\nbbb"]


def test_deterministic() -> None:
    d = doc(("H", sentences(200)), ("J", "para\n\n" * 50))
    assert chunk_document("T", d, target_tokens=60, overlap_tokens=10) == chunk_document(
        "T", d, target_tokens=60, overlap_tokens=10
    )


def test_ordinals_contiguous_and_no_empty() -> None:
    d = doc(("A", sentences(100)), ("B", sentences(100)))
    chunks = chunk_document("T", d, target_tokens=50, overlap_tokens=5)
    assert len(chunks) > 4
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert all(c.text.strip() and c.token_count > 0 for c in chunks)


def test_size_bounds() -> None:
    chunks = chunk_document(
        "Title", doc(("H", sentences(300))), target_tokens=80, overlap_tokens=20
    )
    assert len(chunks) > 3
    assert max(c.token_count for c in chunks) <= 80 + 1


def test_overlap_from_previous_chunk_same_section() -> None:
    chunks = chunk_document(None, doc((None, sentences(60))), target_tokens=60, overlap_tokens=15)
    assert len(chunks) > 2
    for prev, nxt in itertools.pairwise(chunks):
        first_sentence = nxt.text.split(".")[0]
        assert first_sentence in prev.text
        # Overlap starts on a sentence boundary and is bounded by overlap_tokens.
        assert first_sentence.startswith("Sentence")
    # Each chunk goes beyond pure overlap.
    assert len({c.text for c in chunks}) == len(chunks)


def test_no_overlap_across_sections() -> None:
    chunks = chunk_document(
        None, doc(("A", "alpha " * 100), ("B", "beta " * 100)), target_tokens=40, overlap_tokens=10
    )
    for c in chunks:
        assert not ("alpha" in c.text and "beta" in c.text)


def test_giant_single_paragraph_without_punctuation() -> None:
    text = "x" * 10_000
    chunks = chunk_document("T", doc((None, text)), target_tokens=100, overlap_tokens=10)
    assert len(chunks) >= 25
    assert max(c.token_count for c in chunks) <= 101
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_giant_sentenced_paragraph_splits_on_sentences() -> None:
    chunks = chunk_document(None, doc((None, sentences(500))), target_tokens=100, overlap_tokens=0)
    assert all(c.text.rstrip().endswith(".") for c in chunks)


def test_guard_target_greater_than_overlap() -> None:
    with pytest.raises(ValueError, match="greater than"):
        chunk_document("T", doc((None, "x")), target_tokens=50, overlap_tokens=50)
