"""UTF-8/Latin-1 text and Markdown parser with synthetic ATX heading TOC extraction.

Implements Section 2.1 of ``docs/specs/05-ingestion-and-rag.md``.
"""

from __future__ import annotations

import re
from pathlib import Path

from scholia.core.errors import InvalidPageRangeError
from scholia.modules.ingestion.parsers.protocol import (
    ParsedDocument,
    ParsedPage,
    ParseOptions,
)

_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


def decode_text_bytes(raw: bytes) -> str:
    """Decode raw text/Markdown bytes using ``utf-8-sig`` with controlled ``latin-1`` fallback.

    Args:
        raw (bytes): Raw file bytes read from disk or storage.

    Returns:
        str: Decoded text with normalized LF line endings.
    """
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        decoded = raw.decode("latin-1")
    return decoded.replace("\r\n", "\n").replace("\r", "\n")


def extract_markdown_toc(text: str) -> list[tuple[int, str, int]]:
    """Convert Markdown ATX headings (``#``..``######``) into synthetic page-1 TOC entries.

    Ignores heading-like lines appearing inside fenced code blocks (```` ``` ```` or ``~~~``).

    Args:
        text (str): Decoded Markdown content.

    Returns:
        list[tuple[int, str, int]]: Ordered ``(level, title, page_number)`` tuples with
            ``page_number = 1``.
    """
    toc: list[tuple[int, str, int]] = []
    in_fence = False
    fence_char = ""

    for line in text.splitlines():
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            continue

        if in_fence:
            continue

        heading_match = _ATX_HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            if title:
                toc.append((level, title, 1))

    return toc


def parse_text_file(
    file_path: Path,
    mime_type: str,
    options: ParseOptions,
) -> ParsedDocument:
    """Parse a Markdown, plain-text, or CSV file into a single-page ``ParsedDocument``.

    Args:
        file_path (Path): Local filesystem path to the text file.
        mime_type (str): Validated text MIME type (``text/markdown``, ``text/plain``, ``text/csv``).
        options (ParseOptions): Parsing options including optional ``page_start`` / ``page_end``.

    Returns:
        ParsedDocument: Single-page structured document with synthetic TOC for Markdown files.

    Raises:
        InvalidPageRangeError: If ``page_start`` or ``page_end`` falls outside page ``1``.
    """
    start = options.page_start if options.page_start is not None else 1
    end = options.page_end if options.page_end is not None else 1
    if start < 1 or end < 1 or start > end or end > 1:
        raise InvalidPageRangeError(
            f"Requested page range [{start}, {end}] is out of bounds for a 1-page text document."
        )

    raw_bytes = file_path.read_bytes()
    content = decode_text_bytes(raw_bytes)
    toc = extract_markdown_toc(content) if mime_type == "text/markdown" else []

    return ParsedDocument(
        total_pages=1,
        toc=toc,
        pages=[ParsedPage(page_number=1, markdown=content)],
        vlm_pages_used=0,
        skipped_vlm_pages=[],
    )
