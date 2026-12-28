"""Deterministic syllabus window slicing and past-exam question segmentation.

Implements Section 3.1 (Step 1) and Section 3.3 (Step 2) of
``docs/specs/05-ingestion-and-rag.md``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from scholia.modules.ingestion.parsers.protocol import ParsedPage

MAX_FULL_SYLLABUS_PAGES = 15

_SYLLABUS_MARKER_RE = re.compile(
    r"(?:CONTE[ÚU]DO\s+PROGRAM[ÁA]TICO|OBJETOS\s+DE\s+AVALIA[ÇC][ÃA]O|"
    r"PROGRAMA\s+DAS\s+PROVAS|SYLLABUS|ANEXO\s+[IVX0-9]+)",
    re.IGNORECASE,
)
_NUMBERED_LIST_LINE_RE = re.compile(r"^\s*\d+(?:\.\d+)*[\.\)\-]?\s+\S+")

_QUESTION_HEADER_RE = re.compile(
    r"^(?:#{1,6}\s*)?(?:(?:QUEST[ÃA]O|ITEM)\s*0*(\d{1,4})\b|0*(\d{1,4})[\.\)]\s+(?=[A-ZÁÉÍÓÚÂÊÔÃÕÇ(]))",
    re.IGNORECASE,
)
_SHARED_PASSAGE_RANGE_RE = re.compile(
    r"(?:texto(?:\s+associado)?\s+(?:para\s+as|às|as)\s+(?:quest[õo]es|itens)|"
    r"considere\s+o\s+(?:trecho|texto|caso)\s+a\s+seguir\s+para\s+responder\s+(?:às|as)\s+(?:quest[õo]es|itens)|"
    r"com\s+base\s+no\s+texto\s+abaixo.*?quest[õo]es)"
    r"[^\d]{0,40}0*(\d{1,4})\s*(?:a|e|até|\-|\u2013)\s*0*(\d{1,4})\b",
    re.IGNORECASE,
)
_ANSWER_KEY_CUTOFF_RE = re.compile(r"^\s*(?:#{1,6}\s*)?GABARITO\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SegmentedQuestion:
    """Single deterministically segmented raw question block ready for LLM normalization.

    Attributes:
        question_number (str | None): Detected numeric question label (e.g., ``"12"``).
        raw_text (str): Full raw text including any propagated shared passage prefix.
        page_number (int): First 1-based page where this question begins.
        shared_passage (str | None): Shared passage text propagated onto this question, if any.
        derived_image_keys (list[str]): Derived figure storage keys present on the spanned pages.
    """

    question_number: str | None
    raw_text: str
    page_number: int
    shared_passage: str | None = None
    derived_image_keys: list[str] = field(default_factory=list)


def extract_syllabus_window(
    pages: Sequence[ParsedPage],
    *,
    has_explicit_page_range: bool = False,
    max_full_pages: int = MAX_FULL_SYLLABUS_PAGES,
) -> list[ParsedPage]:
    """Select the syllabus-relevant page window to minimize token usage on large notices.

    When ``has_explicit_page_range`` is ``True`` or ``len(pages) <= max_full_pages``, returns
    all parsed pages verbatim. Otherwise scans for programmatic content markers
    (``CONTEÚDO PROGRAMÁTICO``, ``OBJETOS DE AVALIAÇÃO``, ``SYLLABUS``, ``ANEXO`` with numbered
    items) and slices from the first matching page onwards.

    Args:
        pages (Sequence[ParsedPage]): Ordered parsed pages of a ``syllabus`` document.
        has_explicit_page_range (bool, optional): Whether the user explicitly narrowed
            ``page_range_start``/``page_range_end`` on upload. Defaults to ``False``.
        max_full_pages (int, optional): Page threshold below which the entire document is sent.
            Defaults to ``15``.

    Returns:
        list[ParsedPage]: Selected subset (or full list) of pages to feed into
            ``SyllabusExtractorAgent``.
    """
    page_list = list(pages)
    if has_explicit_page_range or len(page_list) <= max_full_pages:
        return page_list

    start_idx: int | None = None
    for idx, page in enumerate(page_list):
        if not _SYLLABUS_MARKER_RE.search(page.markdown):
            continue
        # If the marker is a generic ANEXO, confirm numbered syllabus items exist on the page.
        if "ANEXO" in page.markdown.upper() and not any(
            kw in page.markdown.upper()
            for kw in (
                "CONTEÚDO PROGRAMÁTICO",
                "CONTEUDO PROGRAMATICO",
                "OBJETOS DE AVALIA",
                "SYLLABUS",
            )
        ):
            numbered_lines = sum(
                1 for ln in page.markdown.splitlines() if _NUMBERED_LIST_LINE_RE.match(ln)
            )
            if numbered_lines < 3:
                continue
        start_idx = idx
        break

    if start_idx is None:
        return page_list
    return page_list[start_idx:]


def segment_past_exam_pages(pages: Sequence[ParsedPage]) -> list[SegmentedQuestion]:
    """Segment parsed past-exam pages into atomic raw questions with shared-passage propagation.

    Detects question boundaries (``QUESTÃO N``, ``ITEM N``, or coherent sequential numbering
    ``N. `` / ``N) ``) and propagates shared passage blocks (*"Texto para as questões X a Y"*)
    to every question within ``[X, Y]``. Stops before trailing ``GABARITO`` sections.

    Args:
        pages (Sequence[ParsedPage]): Ordered parsed pages from a ``past_exam`` document.

    Returns:
        list[SegmentedQuestion]: Ordered raw question segments preserving page and figure links.
    """
    if not pages:
        return []

    # Flatten lines across pages while preserving per-line page number and page image keys.
    tagged_lines: list[tuple[int, str]] = []
    images_by_page: dict[int, list[str]] = {}
    for page in pages:
        images_by_page[page.page_number] = list(page.extracted_image_keys)
        for line in page.markdown.splitlines():
            if _ANSWER_KEY_CUTOFF_RE.match(line):
                # Stop ingesting questions once the trailing answer-key appendix begins.
                break
            tagged_lines.append((page.page_number, line))
        else:
            continue
        break

    shared_passages: list[tuple[int, int, str]] = []
    raw_segments: list[tuple[str, int, list[int], list[str]]] = []

    current_q_num: str | None = None
    current_start_page: int = 1
    current_pages: list[int] = []
    current_lines: list[str] = []

    pending_passage_range: tuple[int, int] | None = None
    pending_passage_lines: list[str] = []

    def _flush_passage() -> None:
        nonlocal pending_passage_range, pending_passage_lines
        if pending_passage_range is not None:
            passage_text = "\n".join(pending_passage_lines).strip()
            if passage_text:
                shared_passages.append(
                    (pending_passage_range[0], pending_passage_range[1], passage_text)
                )
            pending_passage_range = None
            pending_passage_lines = []

    def _flush_question() -> None:
        nonlocal current_q_num, current_lines, current_pages
        if current_q_num is not None and current_lines:
            raw_segments.append(
                (current_q_num, current_start_page, list(current_pages), list(current_lines))
            )
        current_q_num = None
        current_lines = []
        current_pages = []

    last_seq_num: int | None = None

    for page_num, line in tagged_lines:
        stripped = line.strip()

        # Check for shared passage header ("Texto para as questões X a Y")
        passage_match = _SHARED_PASSAGE_RANGE_RE.search(stripped)
        if passage_match:
            _flush_question()
            _flush_passage()
            start_q = int(passage_match.group(1))
            end_q = int(passage_match.group(2))
            if start_q <= end_q:
                pending_passage_range = (start_q, end_q)
                pending_passage_lines = [line]
                continue

        header_match = _QUESTION_HEADER_RE.match(stripped)
        if header_match:
            explicit_num = header_match.group(1)
            plain_num = header_match.group(2)
            detected_num_str = explicit_num or plain_num
            detected_int = int(detected_num_str)

            # For plain "N. " numbering (without QUESTÃO/ITEM), require coherent sequence
            # (within +1..+5 of previous question or starting near 1) to avoid splitting lists.
            is_valid_boundary = (
                explicit_num is not None
                or (last_seq_num is None and detected_int <= 5)
                or (last_seq_num is not None and last_seq_num < detected_int <= last_seq_num + 5)
            )

            if is_valid_boundary:
                _flush_passage()
                _flush_question()
                current_q_num = str(detected_int)
                current_start_page = page_num
                current_pages = [page_num]
                current_lines = [line]
                last_seq_num = detected_int
                continue

        if pending_passage_range is not None:
            pending_passage_lines.append(line)
        elif current_q_num is not None:
            current_lines.append(line)
            if page_num not in current_pages:
                current_pages.append(page_num)

    _flush_passage()
    _flush_question()

    results: list[SegmentedQuestion] = []
    for q_num, start_page, spanned_pages, lines_buf in raw_segments:
        q_int = int(q_num)
        matched_passages = [
            text for p_start, p_end, text in shared_passages if p_start <= q_int <= p_end
        ]
        shared_text = "\n\n".join(matched_passages) if matched_passages else None
        body = "\n".join(lines_buf).strip()
        full_text = f"[TEXTO-BASE COMPARTILHADO]\n{shared_text}\n\n{body}" if shared_text else body

        image_keys: list[str] = []
        for pg in spanned_pages:
            for key in images_by_page.get(pg, []):
                if key not in image_keys:
                    image_keys.append(key)

        results.append(
            SegmentedQuestion(
                question_number=q_num,
                raw_text=full_text,
                page_number=start_page,
                shared_passage=shared_text,
                derived_image_keys=image_keys,
            )
        )

    return results
