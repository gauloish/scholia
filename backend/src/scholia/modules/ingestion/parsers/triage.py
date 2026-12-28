"""Deterministic zero-cost PDF page triage rules (T1, T2, T3) and VLM abort policy.

Implements Section 2.3 of ``docs/specs/05-ingestion-and-rag.md``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from scholia.core.config import Settings

DEFAULT_MIN_CHARS_PER_PAGE = 80
DEFAULT_SCANNED_IMAGE_AREA_RATIO = 0.35
DEFAULT_MAX_CORRUPTED_CHAR_RATIO = 0.05
DEFAULT_DEGENERATE_MIN_LINES = 20
DEFAULT_DEGENERATE_MAX_SHORT_LINE_CHARS = 2
DEFAULT_DEGENERATE_SHORT_LINE_RATIO = 0.40
DEFAULT_ABORT_SCANNED_RATIO = 0.70

_CID_TOKEN_RE = re.compile(r"\(cid:\d+\)", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")
_USEFUL_CHAR_RE = re.compile(r"[^\s]")


@dataclass(frozen=True, slots=True)
class TriageThresholds:
    """Configurable thresholds driving deterministic Fast Path page triage.

    Attributes:
        min_chars_per_page (int): Minimum clean character count before triggering T1 when
            combined with large image coverage (``PDF_MIN_CHARS_PER_PAGE``).
        min_scanned_image_area_ratio (float): Minimum fraction of page area covered by images
            required for T1 (defaults to ``0.35``).
        max_corrupted_char_ratio (float): Maximum tolerated ratio of replacement/CID/PUA
            glyphs before triggering T2 (``PDF_MAX_CORRUPTED_CHAR_RATIO``).
        degenerate_min_lines (int): Minimum non-empty lines required before evaluating T3
            (defaults to ``20``).
        degenerate_max_short_line_chars (int): Maximum useful characters on a line considered
            degenerate under T3 (defaults to ``2``).
        degenerate_short_line_ratio (float): Fraction of short lines above which T3 triggers
            (defaults to ``0.40``).
    """

    min_chars_per_page: int = DEFAULT_MIN_CHARS_PER_PAGE
    min_scanned_image_area_ratio: float = DEFAULT_SCANNED_IMAGE_AREA_RATIO
    max_corrupted_char_ratio: float = DEFAULT_MAX_CORRUPTED_CHAR_RATIO
    degenerate_min_lines: int = DEFAULT_DEGENERATE_MIN_LINES
    degenerate_max_short_line_chars: int = DEFAULT_DEGENERATE_MAX_SHORT_LINE_CHARS
    degenerate_short_line_ratio: float = DEFAULT_DEGENERATE_SHORT_LINE_RATIO

    @classmethod
    def from_settings(cls, settings: Settings) -> TriageThresholds:
        """Build ``TriageThresholds`` from validated runtime ``Settings``.

        Args:
            settings (Settings): Application settings carrying PDF triage knobs.

        Returns:
            TriageThresholds: Configured threshold bundle.
        """
        return cls(
            min_chars_per_page=settings.pdf_min_chars_per_page,
            max_corrupted_char_ratio=settings.pdf_max_corrupted_char_ratio,
        )


@dataclass(frozen=True, slots=True)
class TriageResult:
    """Diagnostic outcome of running rules T1, T2, and T3 on a single extracted page.

    Attributes:
        flagged (bool): ``True`` when at least one triage rule flagged the page for VLM.
        reasons (tuple[str, ...]): Machine-readable rule identifiers that fired
            (``"T1_low_density_scanned"``, ``"T2_corrupted_glyphs"``, ``"T3_degenerate_layout"``).
        clean_char_count (int): Number of non-whitespace characters excluding corrupted markers.
        image_area_ratio (float): Clamped ratio of image area to total page area (``0.0..1.0``).
        corrupted_char_ratio (float): Ratio of corrupted glyphs/CID markers to total symbols.
        short_line_ratio (float): Fraction of non-empty lines with ``<= 2`` useful characters.
    """

    flagged: bool
    reasons: tuple[str, ...]
    clean_char_count: int
    image_area_ratio: float
    corrupted_char_ratio: float
    short_line_ratio: float


def _is_pua_char(ch: str) -> bool:
    """Return whether ``ch`` falls inside the Unicode Basic Multilingual Plane PUA range."""
    code = ord(ch)
    return 0xE000 <= code <= 0xF8FF


def evaluate_page_triage(
    text: str,
    *,
    image_area_ratio: float = 0.0,
    thresholds: TriageThresholds | None = None,
) -> TriageResult:
    """Evaluate deterministic triage heuristics T1, T2, and T3 on extracted page text.

    Args:
        text (str): Raw or Markdown text extracted by the Fast Path for a single page.
        image_area_ratio (float, optional): Fraction of total page area covered by embedded
            images (clamped to ``[0.0, 1.0]``). Defaults to ``0.0``.
        thresholds (TriageThresholds | None, optional): Threshold configuration override.
            Defaults to canonical spec defaults.

    Returns:
        TriageResult: Flagging decision, triggered rule names, and diagnostic ratios.
    """
    cfg = thresholds if thresholds is not None else TriageThresholds()
    clamped_image_ratio = max(0.0, min(1.0, float(image_area_ratio)))

    # Collapse each "(cid:NNN)" marker into a single U+FFFD sentinel so glyph corruption ratios
    # measure broken symbols accurately without diluting the denominator with ASCII letters.
    normalized_symbols = _CID_TOKEN_RE.sub("\ufffd", text)
    non_space_chars = [ch for ch in normalized_symbols if not ch.isspace()]
    total_symbols = len(non_space_chars)
    corrupted_count = sum(1 for ch in non_space_chars if ch == "\ufffd" or _is_pua_char(ch))
    corrupted_ratio = (corrupted_count / total_symbols) if total_symbols > 0 else 0.0

    clean_text = _WHITESPACE_RE.sub(" ", _CID_TOKEN_RE.sub("", text)).strip()
    clean_text_without_bad = "".join(
        ch for ch in clean_text if ch != "\ufffd" and not _is_pua_char(ch)
    )
    clean_char_count = len(clean_text_without_bad.strip())

    non_empty_lines = [line.strip() for line in text.splitlines() if line.strip()]
    line_count = len(non_empty_lines)
    short_lines = sum(
        1
        for line in non_empty_lines
        if len(_USEFUL_CHAR_RE.findall(line)) <= cfg.degenerate_max_short_line_chars
    )
    short_line_ratio = (short_lines / line_count) if line_count > 0 else 0.0

    reasons: list[str] = []

    # T1: Scanned low-density page covered substantially by raster image(s)
    if (
        clean_char_count < cfg.min_chars_per_page
        and clamped_image_ratio >= cfg.min_scanned_image_area_ratio
    ):
        reasons.append("T1_low_density_scanned")

    # T2: Corrupted glyphs, CID placeholders, or PUA math characters
    if corrupted_ratio > cfg.max_corrupted_char_ratio:
        reasons.append("T2_corrupted_glyphs")

    # T3: Degenerate verticalized columns or broken table extraction
    if line_count > cfg.degenerate_min_lines and short_line_ratio > cfg.degenerate_short_line_ratio:
        reasons.append("T3_degenerate_layout")

    return TriageResult(
        flagged=bool(reasons),
        reasons=tuple(reasons),
        clean_char_count=clean_char_count,
        image_area_ratio=clamped_image_ratio,
        corrupted_char_ratio=corrupted_ratio,
        short_line_ratio=short_line_ratio,
    )


def should_abort_for_vlm_limit(
    *,
    flagged_count: int,
    target_page_count: int,
    max_vlm_pages: int,
    scanned_ratio_threshold: float = DEFAULT_ABORT_SCANNED_RATIO,
) -> bool:
    """Return whether a document is predominantly scanned and exceeds the VLM page budget.

    Implements the anti-runaway safeguard from ``docs/specs/05-ingestion-and-rag.md`` (§2.3):
    abort with ``vlm_limit_exceeded`` when ``flagged_count > max_vlm_pages`` AND at least
    ``70%`` of the target pages failed triage.

    Args:
        flagged_count (int): Number of target pages flagged by deterministic triage.
        target_page_count (int): Total number of pages inside the requested ``page_range``.
        max_vlm_pages (int): Effective per-document VLM page cap (``MAX_VLM_PAGES_PER_DOC``).
        scanned_ratio_threshold (float, optional): Minimum flagged-to-target ratio triggering
            an explicit abort. Defaults to ``0.70``.

    Returns:
        bool: ``True`` if ingestion should abort with ``vlm_limit_exceeded``.
    """
    if target_page_count <= 0 or flagged_count <= max_vlm_pages:
        return False
    return (flagged_count / target_page_count) >= scanned_ratio_threshold
