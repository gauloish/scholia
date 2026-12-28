"""Abstract ``DocumentParser`` protocol and structured parsed document dataclasses.

Implements Section 5.2 of ``docs/specs/02-system-architecture.md``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import UUID

from scholia.ai.embeddings.protocol import UsageContext


@dataclass(frozen=True, slots=True)
class ParseOptions:
    """Configuration options controlling hybrid PDF/text parsing behavior.

    Attributes:
        page_start (int | None): Optional 1-based inclusive start page filter.
        page_end (int | None): Optional 1-based inclusive end page filter.
        allow_vlm_fallback (bool): Whether failed triage pages may invoke the VLM fallback.
        max_vlm_pages (int): Maximum number of pages permitted for VLM fallback in this run.
        extract_images (bool): Whether embedded figures should be exported as derived assets.
        prefer_dense_tables (bool): Whether to run ``pdfplumber`` table extraction proactively
            on every page (recommended for ``syllabus`` documents).
        usage_context (UsageContext | None): Optional accounting context forwarded to
            ``LLMGateway.extract_from_image`` when VLM fallback executes.
    """

    page_start: int | None = None
    page_end: int | None = None
    allow_vlm_fallback: bool = True
    max_vlm_pages: int = 15
    extract_images: bool = True
    prefer_dense_tables: bool = False
    usage_context: UsageContext | None = None


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """Structured extraction result for a single document page.

    Attributes:
        page_number (int): 1-based page index in the original document.
        markdown (str): Extracted Markdown content (including tables and LaTeX when available).
        used_vlm (bool): Whether this page required multimodal VLM fallback.
        extracted_image_keys (list[str]): Storage keys of figures extracted from this page.
        warnings (list[str]): Non-fatal triage or extraction warnings for observability.
    """

    page_number: int
    markdown: str
    used_vlm: bool = False
    extracted_image_keys: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """Complete structured output emitted by a ``DocumentParser`` implementation.

    Attributes:
        total_pages (int): Total page count of the source document.
        toc (list[tuple[int, str, int]]): Table of contents entries as
            ``(level, title, page_number)``.
        pages (list[ParsedPage]): Ordered list of parsed pages within the requested range.
        vlm_pages_used (int): Count of pages processed via multimodal fallback.
        skipped_vlm_pages (list[int]): Pages flagged by triage that exceeded ``max_vlm_pages``
            or were skipped because VLM fallback was disabled.
    """

    total_pages: int
    toc: list[tuple[int, str, int]]
    pages: list[ParsedPage]
    vlm_pages_used: int = 0
    skipped_vlm_pages: list[int] = field(default_factory=list)


class DocumentParser(Protocol):
    """Abstract parser converting raw PDF, Markdown, or text files into structured pages."""

    async def parse(
        self,
        file_path: Path,
        mime_type: str,
        document_id: UUID,
        options: ParseOptions,
    ) -> ParsedDocument:
        """Extract structured text, TOC, tables, and optional figures from a source file.

        Args:
            file_path (Path): Local readable path to the source document.
            mime_type (str): Validated MIME type (e.g., ``application/pdf``, ``text/markdown``).
            document_id (UUID): Identifier used to namespace derived extracted figures.
            options (ParseOptions): Page range, triage, and VLM fallback limits.

        Returns:
            ParsedDocument: Structured pages, TOC metadata, and VLM fallback accounting.
        """
        ...
