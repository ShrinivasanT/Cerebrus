"""Generate the binary demo fixtures under ``files/`` (deterministic output).

Run from the repo root: ``uv run python infra/demo/drive/build_fixtures.py``.
Produces the DOCX, XLSX, PNG and the two hand-written PDFs. Everything is fictional.
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from docx import Document
from openpyxl import Workbook

FILES = Path(__file__).resolve().parent / "files"
FIXED_DT = datetime(2025, 1, 1, 0, 0, 0)
ZIP_DT = (2025, 1, 1, 0, 0, 0)


def _normalize_zip(data: bytes) -> bytes:
    """Rewrite a zip with fixed member timestamps so the bytes are reproducible."""
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        for name in sorted(src.namelist()):
            info = zipfile.ZipInfo(name, date_time=ZIP_DT)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            body = src.read(name)
            if name == "docProps/core.xml":
                # openpyxl stamps "modified" with the current time on save; pin it.
                body = re.sub(
                    rb"(<dcterms:modified[^>]*>)[^<]*", rb"\g<1>2025-01-01T00:00:00Z", body
                )
            dst.writestr(info, body)
    return out.getvalue()


def build_docx(path: Path) -> None:
    doc = Document()
    props = doc.core_properties
    props.author = "Acme Robotics"
    props.last_modified_by = "Acme Robotics"
    props.created = FIXED_DT
    props.modified = FIXED_DT
    props.title = "Onboarding Guide"
    doc.add_heading("Onboarding Guide", level=1)
    doc.add_paragraph("Welcome to Acme Robotics. This guide is fictional demo content.")
    doc.add_heading("Your first week", level=2)
    doc.add_paragraph("Pick up your laptop from IT on day one.")
    doc.add_paragraph("Meet your manager and your onboarding buddy.")
    doc.add_heading("Benefits and time off", level=2)
    doc.add_paragraph("Ask the people team about holidays and the office schedule.")
    buf = io.BytesIO()
    doc.save(buf)
    path.write_bytes(_normalize_zip(buf.getvalue()))


def build_xlsx(path: Path) -> None:
    wb = Workbook()
    wb.properties.creator = "Acme Robotics"
    wb.properties.lastModifiedBy = "Acme Robotics"
    wb.properties.created = FIXED_DT
    wb.properties.modified = FIXED_DT
    bands = wb.active
    assert bands is not None
    bands.title = "Bands"
    bands.append(["Level", "Min", "Max"])
    for row in (["L1", 50000, 65000], ["L2", 62000, 80000], ["L3", 78000, 100000]):
        bands.append(row)
    notes = wb.create_sheet("Notes")
    notes.append(["Note"])
    notes.append(["Fictional salary bands for the demo corpus."])
    notes.append(["Sentinel: ZQX-RESTRICTED-7731"])
    buf = io.BytesIO()
    wb.save(buf)
    path.write_bytes(_normalize_zip(buf.getvalue()))


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def build_png(path: Path) -> None:
    """A 4x4 solid-colour RGB PNG."""
    width = height = 4
    raw = b"".join(b"\x00" + bytes((30, 90, 200)) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(path: Path, lines: list[str]) -> None:
    """Write a one-page PDF with Helvetica text and a correct xref table."""
    ops = ["BT", "/F1 12 Tf", "14 TL", "72 720 Td"]
    ops.extend(f"({_pdf_escape(line)}) Tj T*" for line in lines)
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    path.write_bytes(bytes(out))


def main() -> None:
    FILES.mkdir(parents=True, exist_ok=True)
    build_docx(FILES / "onboarding_guide.docx")
    build_xlsx(FILES / "salary_bands.xlsx")
    build_png(FILES / "logo.png")
    build_pdf(
        FILES / "press_kit.pdf",
        [
            "Acme Robotics Press Kit",
            "Acme Robotics is a fictional company used for demos.",
            "Founded in 2020. Headquarters: Springfield (fictional).",
            "Press contact: press at demo.test",
        ],
    )
    build_pdf(
        FILES / "vendor_contract.pdf",
        [
            "Vendor Services Agreement",
            "This is a fictional contract between Acme Robotics and Example Supplies Ltd.",
            "Term: twelve months. Payment: net thirty days.",
            "Signed copy held by Legal.",
        ],
    )


if __name__ == "__main__":
    main()
