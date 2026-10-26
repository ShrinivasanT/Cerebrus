"""PPTX parser: one section per slide, including notes."""

from __future__ import annotations

import io

from pptx import Presentation

from brain.parsing.base import ParsedDocument, build_document


def parse_pptx(data: bytes) -> ParsedDocument:
    presentation = Presentation(io.BytesIO(data))
    pairs: list[tuple[str | None, str]] = []
    for number, slide in enumerate(presentation.slides, 1):
        title_shape = slide.shapes.title
        title = title_shape.text_frame.text.strip() if title_shape is not None else ""
        lines: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape is not title_shape:
                lines.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    lines.append(" | ".join(c.text for c in row.cells if c.text.strip()))
        if slide.has_notes_slide:
            lines.append(slide.notes_slide.notes_text_frame.text)
        pairs.append((title or f"Slide {number}", "\n".join(lines)))
    return build_document(pairs)
