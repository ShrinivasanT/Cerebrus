"""XLSX parser: one section per sheet, rows rendered as `header: value; ...`."""

from __future__ import annotations

import io
from collections.abc import Iterable
from typing import Any

import openpyxl

from brain.parsing.base import ParsedDocument, build_document

MAX_ROWS_PER_SHEET = 2000
MAX_CELLS_PER_ROW = 50


def _cell(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _render_rows(rows: Iterable[tuple[Any, ...]]) -> str:
    headers: list[str] | None = None
    out: list[str] = []
    for index, row in enumerate(rows):
        if index >= MAX_ROWS_PER_SHEET:
            break
        cells = [_cell(v) for v in row[:MAX_CELLS_PER_ROW]]
        if headers is None:
            headers = cells
            continue
        parts = []
        for col, value in enumerate(cells):
            if not value:
                continue
            name = headers[col] if col < len(headers) else ""
            parts.append(f"{name}: {value}" if name else value)
        if parts:
            out.append("; ".join(parts))
    return "\n".join(out)


def parse_xlsx(data: bytes) -> ParsedDocument:
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        pairs = [
            (sheet.title, _render_rows(sheet.iter_rows(values_only=True)))
            for sheet in workbook.worksheets
        ]
    finally:
        workbook.close()
    return build_document(pairs)
