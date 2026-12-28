"""Hybrid streaming PDF and text document parser with triage and selective VLM fallback.

Implements the ``DocumentParser`` protocol defined in
``docs/specs/02-system-architecture.md`` (§5.2) and the Fast Path + T1/T2/T3 triage +
multimodal VLM fallback specification in ``docs/specs/05-ingestion-and-rag.md`` (§2).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import fitz
import pdfplumber
from loguru import logger

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.protocol import LLMGateway
from scholia.core.config import Settings
from scholia.core.errors import InvalidPageRangeError, UnsupportedMediaTypeError
from scholia.core.storage.protocol import StorageService
from scholia.modules.ingestion.parsers.protocol import (
    ParsedDocument,
    ParsedPage,
    ParseOptions,
)
from scholia.modules.ingestion.parsers.text_parser import parse_text_file
from scholia.modules.ingestion.parsers.triage import (
    TriageResult,
    TriageThresholds,
    evaluate_page_triage,
    should_abort_for_vlm_limit,
)
from scholia.modules.jobs.errors import JobExecutionError

TEXT_MIME_TYPES: frozenset[str] = frozenset({"text/markdown", "text/plain", "text/csv"})
PDF_MIME_TYPE = "application/pdf"
MIN_EXTRACTED_IMAGE_DIM_PX = 150
REPEATED_IMAGE_PAGE_RATIO = 0.50
MIN_DRAWINGS_FOR_TABLE_CHECK = 4
VLM_PROMPT_VERSION = "v1"

DEFAULT_VLM_EXTRACTION_PROMPT = (
    "Transcribe this rendered document page faithfully into clean GitHub-Flavored Markdown. "
    "Preserve exact reading order across multiple columns, section headings, question numbers, "
    "and legal citations. Render tables as Markdown tables and mathematical expressions in LaTeX "
    "($...$ for inline, $$...$$ for display). Do not summarize, omit, or invent any content."
)

_WHITESPACE_RUN_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class _PositionedBlock:
    """Layout-positioned Markdown block extracted from either PyMuPDF or ``pdfplumber``."""

    x0: float
    y0: float
    x1: float
    y1: float
    markdown: str
    is_table: bool = False


@dataclass(slots=True)
class _FastPathPageResult:
    """Intermediate per-page extraction result before selective VLM resolution."""

    page_number: int
    markdown: str
    triage: TriageResult
    extracted_images: list[tuple[str, bytes]]
    warnings: list[str]


def format_table_as_markdown(rows: list[list[str | None]]) -> str | None:
    """Format an extracted 2D cell grid as a clean GitHub-Flavored Markdown table.

    Args:
        rows (list[list[str | None]]): Raw cell matrix returned by ``pdfplumber``.

    Returns:
        str | None: Valid GFM Markdown table string, or ``None`` if the grid has fewer than
            2 non-empty rows or fewer than 2 columns.
    """
    cleaned_rows: list[list[str]] = []
    for raw_row in rows:
        cleaned = [
            _WHITESPACE_RUN_RE.sub(" ", (cell or "")).strip().replace("|", r"\|")
            for cell in raw_row
        ]
        if any(cleaned):
            cleaned_rows.append(cleaned)

    if len(cleaned_rows) < 2:
        return None

    col_count = max(len(row) for row in cleaned_rows)
    if col_count < 2:
        return None

    non_empty_cells = sum(1 for row in cleaned_rows for cell in row if cell)
    if non_empty_cells < 2:
        return None

    normalized = [row + [""] * (col_count - len(row)) for row in cleaned_rows]
    header = "| " + " | ".join(normalized[0]) + " |"
    separator = "| " + " | ".join("---" for _ in range(col_count)) + " |"
    body = ["| " + " | ".join(row) + " |" for row in normalized[1:]]
    return "\n".join([header, separator, *body])


def _point_inside_bbox(
    cx: float,
    cy: float,
    bbox: tuple[float, float, float, float],
    *,
    margin: float = 2.0,
) -> bool:
    """Return whether ``(cx, cy)`` falls inside ``bbox`` expanded by ``margin`` points."""
    x0, y0, x1, y1 = bbox
    return (x0 - margin) <= cx <= (x1 + margin) and (y0 - margin) <= cy <= (y1 + margin)


def _sort_blocks_spatially(
    blocks: list[_PositionedBlock],
    *,
    page_width: float,
    page_height: float = 0.0,
) -> list[_PositionedBlock]:
    """Order layout blocks preserving two-column reading order within horizontal bands.

    Full-width spanning blocks (headers, shared passage banners, footers, wide tables) divide
    the page into vertical bands; inside each band, left-column blocks are read top-to-bottom
    followed by right-column blocks top-to-bottom when a genuine two-column split exists.

    Args:
        blocks (list[_PositionedBlock]): Unordered text and table blocks from a single page.
        page_width (float): Total page width in PDF points.
        page_height (float, optional): Total page height in PDF points used to recognize
            short left-aligned running headers/footers. Defaults to ``0.0``.

    Returns:
        list[_PositionedBlock]: Blocks ordered in natural human reading sequence.
    """
    if len(blocks) <= 1 or page_width <= 0.0:
        return blocks

    mid_x = page_width / 2.0
    col_margin = page_width * 0.04
    max_col_width = page_width * 0.56
    header_band_y = page_height * 0.08 if page_height > 0.0 else 0.0
    footer_band_y = page_height * 0.88 if page_height > 0.0 else float("inf")

    spanning: list[_PositionedBlock] = []
    left_all: list[_PositionedBlock] = []
    right_all: list[_PositionedBlock] = []

    for blk in blocks:
        width = blk.x1 - blk.x0
        is_running_margin = (header_band_y > 0.0 and blk.y1 <= header_band_y) or (
            blk.y0 >= footer_band_y
        )
        if is_running_margin:
            spanning.append(blk)
        elif not blk.is_table and width < max_col_width and blk.x1 <= (mid_x + col_margin):
            left_all.append(blk)
        elif not blk.is_table and width < max_col_width and blk.x0 >= (mid_x - col_margin):
            right_all.append(blk)
        else:
            spanning.append(blk)

    has_two_columns = False
    if left_all and right_all:
        left_min_y = min(b.y0 for b in left_all)
        left_max_y = max(b.y1 for b in left_all)
        right_min_y = min(b.y0 for b in right_all)
        right_max_y = max(b.y1 for b in right_all)
        # Confirm vertical overlap between left and right columns so staggered single-column
        # indentations are not misclassified as two-column pages.
        has_two_columns = min(left_max_y, right_max_y) > max(left_min_y, right_min_y)

    if not has_two_columns:
        return sorted(blocks, key=lambda b: (round(b.y0, 1), round(b.x0, 1)))

    spanning_sorted = sorted(spanning, key=lambda b: (round(b.y0, 1), round(b.x0, 1)))
    col_blocks = [*left_all, *right_all]
    ordered: list[_PositionedBlock] = []

    def _emit_band(band_blocks: list[_PositionedBlock]) -> None:
        band_left = sorted(
            [b for b in band_blocks if b.x1 <= (mid_x + col_margin)],
            key=lambda b: (round(b.y0, 1), round(b.x0, 1)),
        )
        band_right = sorted(
            [b for b in band_blocks if b.x1 > (mid_x + col_margin)],
            key=lambda b: (round(b.y0, 1), round(b.x0, 1)),
        )
        ordered.extend(band_left)
        ordered.extend(band_right)

    prev_y = float("-inf")
    for span in spanning_sorted:
        band = [b for b in col_blocks if prev_y <= b.y0 < span.y0]
        _emit_band(band)
        ordered.append(span)
        prev_y = span.y0

    trailing = [b for b in col_blocks if b.y0 >= prev_y]
    _emit_band(trailing)
    return ordered


def _compute_image_area_ratio(page: fitz.Page) -> float:
    """Compute the fraction of ``page`` area covered by embedded raster images."""
    page_area = float(page.rect.get_area())
    if page_area <= 0.0:
        return 0.0

    covered_area = 0.0
    seen_xrefs: set[int] = set()
    for img_info in page.get_images(full=True):
        xref = int(img_info[0])
        if xref in seen_xrefs:
            continue
        seen_xrefs.add(xref)
        for rect in page.get_image_rects(xref):
            clipped = rect & page.rect
            if not clipped.is_empty:
                covered_area += float(clipped.get_area())

    return max(0.0, min(1.0, covered_area / page_area))


def _page_has_table_geometry(page: fitz.Page) -> bool:
    """Return whether ``page`` contains vector grid lines likely representing a table."""
    drawings = page.get_drawings()
    return len(drawings) >= MIN_DRAWINGS_FOR_TABLE_CHECK


def _extract_tables_with_pdfplumber(
    plumber_page: Any,
) -> list[_PositionedBlock]:
    """Extract dense tables from a ``pdfplumber`` page as positioned GFM Markdown blocks."""
    table_blocks: list[_PositionedBlock] = []
    for table in plumber_page.find_tables():
        rows = table.extract()
        markdown_table = format_table_as_markdown(rows)
        if markdown_table is None:
            continue
        x0, top, x1, bottom = table.bbox
        table_blocks.append(
            _PositionedBlock(
                x0=float(x0),
                y0=float(top),
                x1=float(x1),
                y1=float(bottom),
                markdown=markdown_table,
                is_table=True,
            )
        )
    return table_blocks


def _extract_text_blocks_pymupdf(
    page: fitz.Page,
    *,
    excluded_bboxes: list[tuple[float, float, float, float]],
) -> list[_PositionedBlock]:
    """Extract positioned text blocks via PyMuPDF while omitting regions replaced by tables."""
    raw_dict: dict[str, Any] = page.get_text("dict")
    result: list[_PositionedBlock] = []

    for block in raw_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        bbox = block.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        cx = (x0 + x1) / 2.0
        cy = (y0 + y1) / 2.0
        if any(_point_inside_bbox(cx, cy, tb) for tb in excluded_bboxes):
            continue

        lines_text: list[str] = []
        for line in block.get("lines", []):
            spans_text = "".join(str(span.get("text", "")) for span in line.get("spans", []))
            cleaned_line = spans_text.rstrip()
            if cleaned_line.strip():
                lines_text.append(cleaned_line)

        if not lines_text:
            continue

        result.append(
            _PositionedBlock(
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                markdown="\n".join(lines_text),
                is_table=False,
            )
        )

    return result


def _extract_page_derived_images(
    doc: fitz.Document,
    page: fitz.Page,
    *,
    page_number: int,
    repeated_xrefs: set[int],
) -> list[tuple[str, bytes]]:
    """Extract qualifying raster figures (>= 150x150 px, non-repeated) as RGB PNG bytes."""
    extracted: list[tuple[str, bytes]] = []
    seen_on_page: set[int] = set()
    img_counter = 0

    for img_info in page.get_images(full=False):
        xref = int(img_info[0])
        if xref in repeated_xrefs or xref in seen_on_page:
            continue
        seen_on_page.add(xref)

        pix: fitz.Pixmap | None = None
        rgb_pix: fitz.Pixmap | None = None
        try:
            pix = fitz.Pixmap(doc, xref)
            if pix.width < MIN_EXTRACTED_IMAGE_DIM_PX or pix.height < MIN_EXTRACTED_IMAGE_DIM_PX:
                continue
            if pix.n - pix.alpha > 3 or pix.colorspace is None:
                rgb_pix = fitz.Pixmap(fitz.csRGB, pix)
                png_bytes = rgb_pix.tobytes("png")
            else:
                png_bytes = pix.tobytes("png")
            img_counter += 1
            extracted.append((f"page_{page_number}_img_{img_counter}.png", png_bytes))
        except Exception as exc:
            logger.warning(
                "Skipping unextractable image xref={} on page {}: {}",
                xref,
                page_number,
                exc,
            )
        finally:
            rgb_pix = None
            pix = None

    return extracted


def _render_single_page_png_sync(file_path: Path, page_number: int, dpi: int) -> bytes:
    """Render a single 1-based PDF page into PNG bytes and immediately release memory."""
    doc = fitz.open(file_path)
    pix: fitz.Pixmap | None = None
    try:
        page = doc.load_page(page_number - 1)
        scale = dpi / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        return bytes(pix.tobytes("png"))
    finally:
        pix = None
        doc.close()


class HybridDocumentParser:
    """Hybrid streaming ``DocumentParser`` combining PyMuPDF, ``pdfplumber``, triage, and VLM.

    Processes PDFs one page at a time to stay strictly within the worker memory budget
    (``RNF-01``) without loading any local neural OCR/layout models into RAM.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        storage: StorageService | None = None,
        llm_gateway: LLMGateway | None = None,
        vlm_prompt: str = DEFAULT_VLM_EXTRACTION_PROMPT,
    ) -> None:
        """Initialize the hybrid document parser.

        Args:
            settings (Settings): Validated runtime settings providing triage thresholds,
                ``MAX_VLM_PAGES_PER_DOC``, and ``VLM_RENDER_DPI``.
            storage (StorageService | None, optional): Storage service used to persist
                extracted derived figures (``put_derived``) when ``options.extract_images=True``.
            llm_gateway (LLMGateway | None, optional): LLM gateway used exclusively for
                selective multimodal VLM fallback on triage-flagged pages.
            vlm_prompt (str, optional): Prompt sent to ``LLMGateway.extract_from_image``.
                Defaults to ``DEFAULT_VLM_EXTRACTION_PROMPT``.
        """
        self._settings = settings
        self._storage = storage
        self._llm_gateway = llm_gateway
        self._vlm_prompt = vlm_prompt
        self._thresholds = TriageThresholds.from_settings(settings)

    def _run_pdf_fast_path_sync(
        self,
        file_path: Path,
        options: ParseOptions,
    ) -> tuple[int, list[tuple[int, str, int]], list[_FastPathPageResult]]:
        """Execute streaming Fast Path extraction across the requested PDF page range."""
        try:
            doc = fitz.open(file_path)
        except Exception as exc:
            raise JobExecutionError(
                "corrupted_pdf",
                f"Failed to open PDF file '{file_path.name}': {exc}",
                retryable=False,
            ) from exc

        plumber_doc: Any | None = None
        try:
            total_pages = int(doc.page_count)
            if total_pages <= 0:
                raise JobExecutionError(
                    "corrupted_pdf",
                    f"PDF file '{file_path.name}' contains zero pages.",
                    retryable=False,
                )

            start_page = options.page_start if options.page_start is not None else 1
            end_page = options.page_end if options.page_end is not None else total_pages
            if start_page < 1 or end_page < 1 or start_page > end_page or end_page > total_pages:
                raise InvalidPageRangeError(
                    f"Requested page range [{start_page}, {end_page}] is invalid for a "
                    f"{total_pages}-page PDF."
                )

            raw_toc = doc.get_toc(simple=True)
            toc: list[tuple[int, str, int]] = [
                (int(level), str(title).strip(), int(page_num))
                for level, title, page_num in raw_toc
                if str(title).strip() and int(page_num) >= 1
            ]

            target_page_numbers = list(range(start_page, end_page + 1))

            # Detect repeated logos/watermarks (> 50% of pages) via lightweight xref counts.
            repeated_xrefs: set[int] = set()
            if (
                options.extract_images
                and self._storage is not None
                and len(target_page_numbers) >= 2
            ):
                xref_page_counts: Counter[int] = Counter()
                for page_num in target_page_numbers:
                    page = doc.load_page(page_num - 1)
                    page_xrefs = {int(info[0]) for info in page.get_images(full=False)}
                    for xref in page_xrefs:
                        xref_page_counts[xref] += 1
                threshold_pages = len(target_page_numbers) * REPEATED_IMAGE_PAGE_RATIO
                repeated_xrefs = {
                    xref for xref, count in xref_page_counts.items() if count > threshold_pages
                }

            fast_results: list[_FastPathPageResult] = []
            for page_num in target_page_numbers:
                page = doc.load_page(page_num - 1)
                table_blocks: list[_PositionedBlock] = []

                if options.prefer_dense_tables or _page_has_table_geometry(page):
                    if plumber_doc is None:
                        plumber_doc = pdfplumber.open(file_path)
                    plumber_page = plumber_doc.pages[page_num - 1]
                    table_blocks = _extract_tables_with_pdfplumber(plumber_page)
                    plumber_page.flush_cache()

                excluded_bboxes = [(tb.x0, tb.y0, tb.x1, tb.y1) for tb in table_blocks]
                text_blocks = _extract_text_blocks_pymupdf(
                    page,
                    excluded_bboxes=excluded_bboxes,
                )
                ordered_blocks = _sort_blocks_spatially(
                    [*text_blocks, *table_blocks],
                    page_width=float(page.rect.width),
                    page_height=float(page.rect.height),
                )
                markdown = "\n\n".join(block.markdown for block in ordered_blocks).strip()

                image_area_ratio = _compute_image_area_ratio(page)
                triage = evaluate_page_triage(
                    markdown,
                    image_area_ratio=image_area_ratio,
                    thresholds=self._thresholds,
                )

                extracted_images: list[tuple[str, bytes]] = []
                if options.extract_images and self._storage is not None:
                    extracted_images = _extract_page_derived_images(
                        doc,
                        page,
                        page_number=page_num,
                        repeated_xrefs=repeated_xrefs,
                    )

                fast_results.append(
                    _FastPathPageResult(
                        page_number=page_num,
                        markdown=markdown,
                        triage=triage,
                        extracted_images=extracted_images,
                        warnings=[],
                    )
                )

            return total_pages, toc, fast_results
        finally:
            if plumber_doc is not None:
                plumber_doc.close()
            doc.close()

    async def parse(
        self,
        file_path: Path,
        mime_type: str,
        document_id: UUID,
        options: ParseOptions,
    ) -> ParsedDocument:
        """Parse a PDF, Markdown, or plain-text file with triage and selective VLM fallback.

        Args:
            file_path (Path): Local readable path to the source document.
            mime_type (str): Validated MIME type (``application/pdf``, ``text/markdown``,
                ``text/plain``, or ``text/csv``).
            document_id (UUID): Logical document identifier for derived figure storage keys.
            options (ParseOptions): Page range, image extraction, and VLM fallback limits.

        Returns:
            ParsedDocument: Structured pages, TOC metadata, and VLM fallback counters.

        Raises:
            UnsupportedMediaTypeError: If ``mime_type`` is not a supported document format.
            InvalidPageRangeError: If ``options.page_start``/``page_end`` are out of bounds.
            JobExecutionError: With ``corrupted_pdf`` if the PDF cannot be opened/has 0 pages,
                or ``vlm_limit_exceeded`` if >= 70% of target pages fail triage and exceed
                ``MAX_VLM_PAGES_PER_DOC``.
        """
        normalized_mime = mime_type.split(";", 1)[0].strip().lower()
        if normalized_mime in TEXT_MIME_TYPES:
            return await asyncio.to_thread(parse_text_file, file_path, normalized_mime, options)

        if normalized_mime != PDF_MIME_TYPE:
            raise UnsupportedMediaTypeError(
                f"Unsupported MIME type '{mime_type}' for HybridDocumentParser."
            )

        total_pages, toc, fast_results = await asyncio.to_thread(
            self._run_pdf_fast_path_sync,
            file_path,
            options,
        )

        effective_max_vlm = min(
            max(0, options.max_vlm_pages),
            self._settings.max_vlm_pages_per_doc,
        )
        flagged_pages = [item for item in fast_results if item.triage.flagged]

        if should_abort_for_vlm_limit(
            flagged_count=len(flagged_pages),
            target_page_count=len(fast_results),
            max_vlm_pages=effective_max_vlm,
        ):
            raise JobExecutionError(
                "vlm_limit_exceeded",
                (
                    f"Document contains {len(flagged_pages)} of {len(fast_results)} scanned or "
                    f"corrupted pages, exceeding MAX_VLM_PAGES_PER_DOC ({effective_max_vlm})."
                ),
                retryable=False,
            )

        usage_context = (
            options.usage_context
            if options.usage_context is not None
            else UsageContext(
                owner_id=self._settings.default_local_user_id,
                exam_id=None,
                job_id=None,
                agent_role="vision_parser",
                prompt_version=VLM_PROMPT_VERSION,
            )
        )

        parsed_pages: list[ParsedPage] = []
        vlm_pages_used = 0
        skipped_vlm_pages: list[int] = []

        for item in fast_results:
            image_keys: list[str] = []
            if self._storage is not None and item.extracted_images:
                for rel_name, png_bytes in item.extracted_images:
                    key = await self._storage.put_derived(document_id, rel_name, png_bytes)
                    image_keys.append(key)

            markdown = item.markdown
            used_vlm = False
            warnings = list(item.warnings)

            if item.triage.flagged:
                reasons_str = ", ".join(item.triage.reasons)
                if (
                    options.allow_vlm_fallback
                    and self._llm_gateway is not None
                    and vlm_pages_used < effective_max_vlm
                ):
                    png_bytes = await asyncio.to_thread(
                        _render_single_page_png_sync,
                        file_path,
                        item.page_number,
                        self._settings.vlm_render_dpi,
                    )
                    cache_key_seed = hashlib.sha256(png_bytes).hexdigest()
                    vlm_response = await self._llm_gateway.extract_from_image(
                        png_bytes,
                        self._vlm_prompt,
                        cache_key_seed=cache_key_seed,
                        context=usage_context,
                    )
                    markdown = vlm_response.text.strip()
                    used_vlm = True
                    vlm_pages_used += 1
                    warnings.append(
                        f"Page {item.page_number} processed via VLM fallback ({reasons_str})."
                    )
                else:
                    skipped_vlm_pages.append(item.page_number)
                    if not options.allow_vlm_fallback:
                        warnings.append(
                            f"Page {item.page_number} flagged by triage ({reasons_str}) "
                            "but VLM fallback was disabled."
                        )
                    elif self._llm_gateway is None:
                        warnings.append(
                            f"Page {item.page_number} flagged by triage ({reasons_str}) "
                            "but no LLMGateway was configured."
                        )
                    else:
                        warnings.append(
                            f"Page {item.page_number} flagged by triage ({reasons_str}) "
                            f"and skipped after reaching MAX_VLM_PAGES_PER_DOC "
                            f"({effective_max_vlm})."
                        )

            parsed_pages.append(
                ParsedPage(
                    page_number=item.page_number,
                    markdown=markdown,
                    used_vlm=used_vlm,
                    extracted_image_keys=image_keys,
                    warnings=warnings,
                )
            )

        return ParsedDocument(
            total_pages=total_pages,
            toc=toc,
            pages=parsed_pages,
            vlm_pages_used=vlm_pages_used,
            skipped_vlm_pages=skipped_vlm_pages,
        )
