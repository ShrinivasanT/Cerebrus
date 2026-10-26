"""DOCX parser: sections split on Heading-style paragraphs; table cells included."""

from __future__ import annotations

import io

import docx
from docx.table import Table
from docx.text.paragraph import Paragraph

from brain.parsing.base import ParsedDocument, build_document


def _is_heading(paragraph: Paragraph) -> bool:
    style = paragraph.style
    name = style.name if style is not None and style.name else ""
    return name.startswith("Heading") or name == "Title"


def parse_docx(data: bytes) -> ParsedDocument:
    document = docx.Document(io.BytesIO(data))
    pairs: list[tuple[str | None, str]] = []
    heading: str | None = None
    lines: list[str] = []
    # iter_inner_content yields paragraphs and tables in document order.
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            if _is_heading(block) and block.text.strip():
                pairs.append((heading, "\n".join(lines)))
                heading, lines = block.text, []
            else:
                lines.append(block.text)
        elif isinstance(block, Table):
            for row in block.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
    pairs.append((heading, "\n".join(lines)))
    return build_document(pairs)
