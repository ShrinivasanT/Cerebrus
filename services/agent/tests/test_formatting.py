from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import uuid

from _fakes_graph import make_chunk

from agent.formatting import format_reply


def test_sources_block() -> None:
    a = make_chunk(title="Handbook", url="https://x.test/h")
    b = make_chunk(title=None, url=None, external_id="file-9")
    out = format_reply("Body [1][2]", [a, b])
    assert out == "Body [1][2]\n\nSources:\n[1] Handbook\nhttps://x.test/h\n[2] file-9"


def test_dedupe_by_document() -> None:
    doc = uuid.uuid4()
    a = make_chunk(document_id=doc, title="A")
    b = make_chunk(document_id=doc, title="A")
    c = make_chunk(title="C", url=None)
    out = format_reply("t", [a, b, c])
    assert out.count("[1]") == 1
    assert "[2] C" in out
    assert "[3]" not in out


def test_no_cited_no_sources() -> None:
    assert format_reply("hello", []) == "hello"


def test_length_cap_truncates_body_keeps_sources() -> None:
    a = make_chunk(title="T", url="https://x.test/t")
    out = format_reply("word " * 3000, [a])
    assert len(out) <= 4096
    assert out.endswith("[1] T\nhttps://x.test/t")
    assert "Sources:" in out


def test_small_limit_and_many_sources() -> None:
    chunks = [make_chunk(title="T" * 200, url="https://x.test/" + "u" * 300) for _ in range(30)]
    out = format_reply("body", chunks, limit=500)
    assert len(out) <= 500


def test_unsafe_url_and_titles_sanitised() -> None:
    a = make_chunk(title="Line1\nLine2\x00", url="javascript:alert(1)")
    out = format_reply("b", [a])
    assert "javascript" not in out
    assert "[1] Line1 Line2" in out
    assert "\x00" not in out
