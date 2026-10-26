"""Parser tests. All fixtures are generated in memory."""

from __future__ import annotations

import io

import docx
import openpyxl
import pytest
from pptx import Presentation

from brain.parsing import (
    SUPPORTED_MIME_TYPES,
    ParseError,
    UnsupportedType,
    parse,
)
from brain.parsing.excel import MAX_CELLS_PER_ROW, MAX_ROWS_PER_SHEET

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def make_pdf(pages: list[str]) -> bytes:
    """Hand-build a minimal valid PDF with one Helvetica text line per page."""
    objs: list[bytes] = []
    n = len(pages)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    font_id = 3 + 2 * n
    for i, text in enumerate(pages):
        page_id = 3 + 2 * i
        stream = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET".encode() if text else b""
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {page_id + 1} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        objs.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_supported_types() -> None:
    assert {"text/plain", "text/markdown", "text/csv", "application/json", "application/pdf"} <= (
        SUPPORTED_MIME_TYPES
    )
    assert {DOCX, XLSX, PPTX} <= SUPPORTED_MIME_TYPES


@pytest.mark.parametrize("mime", ["text/plain", "text/csv", "application/json"])
def test_plain_single_section(mime: str) -> None:
    doc = parse(b"hello   world\r\n\r\n\r\n\r\nsecond", mime)
    assert len(doc.sections) == 1
    assert doc.sections[0].heading is None
    assert doc.sections[0].text == "hello world\n\nsecond"


def test_invalid_utf8_is_replaced() -> None:
    doc = parse(b"caf\xe9 ok", "text/plain")
    assert "�" in doc.sections[0].text


def test_nul_stripped() -> None:
    doc = parse(b"ab\x00cd", "text/plain")
    assert doc.sections[0].text == "abcd"


def test_empty_text_has_no_sections() -> None:
    assert parse(b"  \n\n ", "text/plain").sections == []


def test_markdown_headings() -> None:
    md = b"intro line\n\n# One\nbody one\n\n## Two\nbody two\n```\n# not a heading\n```\n"
    doc = parse(md, "text/markdown")
    assert [s.heading for s in doc.sections] == [None, "One", "Two"]
    assert doc.sections[0].text == "intro line"
    assert "# not a heading" in doc.sections[2].text


def test_markdown_empty_sections_dropped() -> None:
    doc = parse(b"# A\n# B\ntext", "text/markdown")
    assert [s.heading for s in doc.sections] == ["B"]


def test_pdf_pages() -> None:
    doc = parse(make_pdf(["alpha beta", "", "gamma delta"]), "application/pdf")
    assert [s.heading for s in doc.sections] == ["Page 1", "Page 3"]
    assert doc.sections[0].text == "alpha beta"
    assert doc.sections[1].text == "gamma delta"


def test_docx_headings_and_tables() -> None:
    d = docx.Document()
    d.add_paragraph("preamble")
    d.add_heading("Policies", level=1)
    d.add_paragraph("be nice")
    table = d.add_table(rows=2, cols=2)
    for r, row in enumerate([["Name", "Role"], ["Ada", "Engineer"]]):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    d.add_heading("Empty", level=2)
    d.add_heading("Last", level=2)
    d.add_paragraph("end")
    buf = io.BytesIO()
    d.save(buf)
    doc = parse(buf.getvalue(), DOCX)
    assert [s.heading for s in doc.sections] == [None, "Policies", "Last"]
    assert doc.sections[0].text == "preamble"
    assert "be nice" in doc.sections[1].text
    assert "Ada | Engineer" in doc.sections[1].text


def _xlsx(rows_by_sheet: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)  # type: ignore[arg-type]
    for name, rows in rows_by_sheet.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_sheets_and_headers() -> None:
    data = _xlsx(
        {
            "Bands": [["Level", "Min", "Max"], ["L1", 50, 70], ["L2", 70, None]],
            "Other": [["x"], ["y"]],
        }
    )
    doc = parse(data, XLSX)
    assert [s.heading for s in doc.sections] == ["Bands", "Other"]
    assert doc.sections[0].text == "Level: L1; Min: 50; Max: 70\nLevel: L2; Min: 70"
    assert doc.sections[1].text == "x: y"


def test_xlsx_row_and_cell_caps() -> None:
    wide = [f"h{i}" for i in range(MAX_CELLS_PER_ROW + 10)]
    rows: list[list[object]] = [wide]
    rows += [[f"v{i}"] + ["c"] * (MAX_CELLS_PER_ROW + 9) for i in range(MAX_ROWS_PER_SHEET + 50)]
    doc = parse(_xlsx({"Big": rows}), XLSX)
    lines = doc.sections[0].text.split("\n")
    # Header row counts toward the cap.
    assert len(lines) == MAX_ROWS_PER_SHEET - 1
    assert lines[0].count(";") == MAX_CELLS_PER_ROW - 1
    assert "h50" not in lines[0]


def test_pptx_slides_and_notes() -> None:
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "Roadmap"  # type: ignore[union-attr]
    s1.placeholders[1].text = "ship the thing"
    s1.notes_slide.notes_text_frame.text = "speaker says hi"  # type: ignore[union-attr]
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    box = s2.shapes.add_textbox(0, 0, 100, 100)
    box.text_frame.text = "untitled body"
    prs.slides.add_slide(prs.slide_layouts[6])  # empty slide dropped
    buf = io.BytesIO()
    prs.save(buf)
    doc = parse(buf.getvalue(), PPTX)
    assert [s.heading for s in doc.sections] == ["Roadmap", "Slide 2"]
    assert "ship the thing" in doc.sections[0].text
    assert "speaker says hi" in doc.sections[0].text
    assert doc.sections[1].text == "untitled body"


def test_unsupported_type() -> None:
    with pytest.raises(UnsupportedType, match="unsupported type: image/png"):
        parse(b"x", "image/png")


@pytest.mark.parametrize("mime", ["application/pdf", DOCX, XLSX, PPTX])
def test_corrupt_input_message_has_no_content(mime: str) -> None:
    secret = b"TOP-SECRET-PAYLOAD"
    with pytest.raises(ParseError) as info:
        parse(secret, mime)
    assert "SECRET" not in str(info.value)
    assert str(info.value).isidentifier()
