"""PDF parser: one section per page."""

from __future__ import annotations

import io

from pypdf import PdfReader

from brain.parsing.base import ParsedDocument, build_document


def parse_pdf(data: bytes) -> ParsedDocument:
    reader = PdfReader(io.BytesIO(data))
    pairs = [(f"Page {n}", page.extract_text() or "") for n, page in enumerate(reader.pages, 1)]
    return build_document(pairs)
