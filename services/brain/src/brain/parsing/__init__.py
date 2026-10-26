"""Document parsing: bytes + mime type -> sections of normalized text.

`parse` is synchronous and pure; async callers run it in a thread. Errors never carry
document content (only the exception type name), per the "no content in logs" rule.
"""

from __future__ import annotations

from collections.abc import Callable

from brain.parsing.base import ParsedDocument, ParseError, Section, UnsupportedType
from brain.parsing.excel import parse_xlsx
from brain.parsing.pdf import parse_pdf
from brain.parsing.slides import parse_pptx
from brain.parsing.text import parse_markdown, parse_plain
from brain.parsing.word import parse_docx

_PARSERS: dict[str, Callable[[bytes], ParsedDocument]] = {
    "text/plain": parse_plain,
    "text/csv": parse_plain,
    "application/json": parse_plain,
    "text/markdown": parse_markdown,
    "application/pdf": parse_pdf,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": parse_docx,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": parse_xlsx,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": parse_pptx,
}

SUPPORTED_MIME_TYPES: frozenset[str] = frozenset(_PARSERS)


def parse(data: bytes, mime_type: str) -> ParsedDocument:
    """Parse `data` according to `mime_type`.

    Raises `UnsupportedType` for unknown types and `ParseError(<exception type name>)` for
    corrupt input.
    """
    base_type = mime_type.split(";", 1)[0].strip().lower()
    parser = _PARSERS.get(base_type)
    if parser is None:
        raise UnsupportedType(f"unsupported type: {mime_type}")
    try:
        return parser(data)
    except Exception as exc:
        # Deliberately drop the message and traceback context: they can quote content.
        raise ParseError(type(exc).__name__) from None


__all__ = [
    "SUPPORTED_MIME_TYPES",
    "ParseError",
    "ParsedDocument",
    "Section",
    "UnsupportedType",
    "parse",
]
