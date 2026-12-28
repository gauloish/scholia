"""Structure-aware recursive bibliographic chunker preserving scholia metadata.

Implements Section 3.2 of ``docs/specs/05-ingestion-and-rag.md``:
- Deterministic ``cl100k_base`` token counting via ``tiktoken`` (with offline fallback);
- Target window 400-600 tokens, hard floor 80 tokens, hard ceiling 700 tokens;
- 60-80 token sentence-boundary overlap strictly within the same chapter;
- Atomic preservation of Markdown tables and display LaTeX blocks (``$$...$$``).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import tiktoken
from loguru import logger

from scholia.modules.ingestion.parsers.protocol import ParsedDocument

DEFAULT_TARGET_MIN_TOKENS = 400
DEFAULT_TARGET_MAX_TOKENS = 600
DEFAULT_HARD_MIN_TOKENS = 80
DEFAULT_HARD_MAX_TOKENS = 700
DEFAULT_OVERLAP_MIN_TOKENS = 60
DEFAULT_OVERLAP_MAX_TOKENS = 80

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_FALLBACK_TOKEN_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)


@lru_cache(maxsize=1)
def _get_cl100k_encoding() -> Any | None:
    """Return cached ``tiktoken`` ``cl100k_base`` encoding, or ``None`` if unavailable offline."""
    try:
        return tiktoken.get_encoding("cl100k_base")
    except Exception as exc:
        logger.debug(
            "tiktoken cl100k_base encoding unavailable offline ({}); using deterministic fallback.",
            exc,
        )
        return None


def count_tokens(text: str) -> int:
    """Count tokens deterministically using ``tiktoken`` ``cl100k_base`` with offline fallback.

    Args:
        text (str): Input text to measure.

    Returns:
        int: Non-negative token count (``0`` for empty/whitespace-only strings).
    """
    if not text or not text.strip():
        return 0
    encoding = _get_cl100k_encoding()
    if encoding is not None:
        return len(encoding.encode(text, disallowed_special=()))
    # Offline deterministic approximation calibrated closely to cl100k_base on PT-BR/EN prose.
    raw_units = len(_FALLBACK_TOKEN_RE.findall(text))
    return max(1, round(raw_units * 1.25))


@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    """Configurable token bounds for structure-aware bibliographic chunking.

    Attributes:
        target_min_tokens (int): Lower bound of the preferred chunk window (default ``400``).
        target_max_tokens (int): Upper bound of the preferred chunk window (default ``600``).
        hard_min_tokens (int): Minimum chunk token size before merging with an adjacent chunk
            in the same chapter (default ``80``).
        hard_max_tokens (int): Hard token ceiling for any emitted chunk (default ``700``).
        overlap_min_tokens (int): Minimum overlap carried across consecutive chunks in the
            same chapter (default ``60``).
        overlap_max_tokens (int): Maximum overlap carried across consecutive chunks in the
            same chapter (default ``80``).
    """

    target_min_tokens: int = DEFAULT_TARGET_MIN_TOKENS
    target_max_tokens: int = DEFAULT_TARGET_MAX_TOKENS
    hard_min_tokens: int = DEFAULT_HARD_MIN_TOKENS
    hard_max_tokens: int = DEFAULT_HARD_MAX_TOKENS
    overlap_min_tokens: int = DEFAULT_OVERLAP_MIN_TOKENS
    overlap_max_tokens: int = DEFAULT_OVERLAP_MAX_TOKENS


@dataclass(frozen=True, slots=True)
class BibliographyChunkDraft:
    """Ready-to-persist bibliographic chunk carrying full scholia citation provenance.

    Attributes:
        chunk_index (int): Zero-based sequential chunk index within the source document.
        content (str): Final chunk text stored verbatim in ``document_chunks.content``.
        content_hash (str): Lowercase 64-character SHA-256 hash of ``content``.
        token_count (int): Positive token count of ``content``.
        work_title (str): Source work title for scholia display.
        author (str | None): Optional author name.
        chapter (str | None): Active chapter title tracked via TOC and headings.
        section (str | None): Active section title tracked via TOC and headings.
        page_start (int | None): Minimum 1-based page number spanned by this chunk.
        page_end (int | None): Maximum 1-based page number spanned by this chunk.
    """

    chunk_index: int
    content: str
    content_hash: str
    token_count: int
    work_title: str
    author: str | None
    chapter: str | None
    section: str | None
    page_start: int | None
    page_end: int | None


@dataclass(frozen=True, slots=True)
class _StructuralBlock:
    """Atomic paragraph, table, or display LaTeX block annotated with structural provenance."""

    text: str
    chapter: str | None
    section: str | None
    page_number: int
    is_atomic: bool = False


@dataclass(slots=True)
class _MutableChunk:
    """Accumulator used during chapter-scoped chunk assembly and tail merging."""

    parts: list[str]
    chapter: str | None
    section: str | None
    page_start: int
    page_end: int

    @property
    def content(self) -> str:
        """Render assembled chunk text separated by blank lines."""
        return "\n\n".join(part for part in self.parts if part.strip()).strip()


def _toc_state_for_page(
    toc: list[tuple[int, str, int]],
    page_number: int,
) -> tuple[str | None, str | None]:
    """Resolve the active ``(chapter, section)`` from PDF TOC entries up to ``page_number``."""
    chapter: str | None = None
    section: str | None = None
    for level, title, toc_page in toc:
        if toc_page > page_number:
            break
        cleaned = title.strip()
        if not cleaned:
            continue
        if level <= 1:
            chapter = cleaned
            section = None
        else:
            section = cleaned
    return chapter, section


def _parse_page_into_blocks(
    markdown: str,
    *,
    page_number: int,
    initial_chapter: str | None,
    initial_section: str | None,
) -> tuple[list[_StructuralBlock], str | None, str | None]:
    """Split a page's Markdown into paragraphs, atomic tables, and atomic ``$$...$$`` blocks."""
    blocks: list[_StructuralBlock] = []
    chapter = initial_chapter
    section = initial_section

    lines = markdown.splitlines()
    idx = 0
    paragraph_buf: list[str] = []

    def _flush_paragraph() -> None:
        if paragraph_buf:
            text = "\n".join(paragraph_buf).strip()
            if text:
                blocks.append(
                    _StructuralBlock(
                        text=text,
                        chapter=chapter,
                        section=section,
                        page_number=page_number,
                        is_atomic=False,
                    )
                )
            paragraph_buf.clear()

    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()

        if not stripped:
            _flush_paragraph()
            idx += 1
            continue

        # Track inline Markdown headings to update chapter/section state machine
        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            _flush_paragraph()
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            if level == 1:
                chapter = title
                section = None
            else:
                section = title
            blocks.append(
                _StructuralBlock(
                    text=stripped,
                    chapter=chapter,
                    section=section,
                    page_number=page_number,
                    is_atomic=False,
                )
            )
            idx += 1
            continue

        # Atomic display LaTeX block (single-line $$...$$ or multi-line $$ ... $$)
        if stripped.startswith("$$"):
            _flush_paragraph()
            if stripped.endswith("$$") and len(stripped) > 4:
                blocks.append(
                    _StructuralBlock(
                        text=stripped,
                        chapter=chapter,
                        section=section,
                        page_number=page_number,
                        is_atomic=True,
                    )
                )
                idx += 1
                continue

            latex_lines = [line]
            idx += 1
            while idx < len(lines):
                latex_lines.append(lines[idx])
                if lines[idx].strip().endswith("$$"):
                    idx += 1
                    break
                idx += 1
            blocks.append(
                _StructuralBlock(
                    text="\n".join(latex_lines).strip(),
                    chapter=chapter,
                    section=section,
                    page_number=page_number,
                    is_atomic=True,
                )
            )
            continue

        # Atomic Markdown GFM table (2+ consecutive pipe-delimited lines)
        if _TABLE_LINE_RE.match(line):
            _flush_paragraph()
            table_lines = [line]
            idx += 1
            while idx < len(lines) and _TABLE_LINE_RE.match(lines[idx]):
                table_lines.append(lines[idx])
                idx += 1
            blocks.append(
                _StructuralBlock(
                    text="\n".join(table_lines).strip(),
                    chapter=chapter,
                    section=section,
                    page_number=page_number,
                    is_atomic=True,
                )
            )
            continue

        paragraph_buf.append(line)
        idx += 1

    _flush_paragraph()
    return blocks, chapter, section


def _split_oversized_text(text: str, *, max_tokens: int) -> list[str]:
    """Split a single text block exceeding ``max_tokens`` along sentence then word boundaries."""
    if count_tokens(text) <= max_tokens:
        return [text]

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    if len(sentences) <= 1:
        # Fallback to word-level slicing when a single sentence exceeds max_tokens
        words = text.split()
        pieces: list[str] = []
        current_words: list[str] = []
        for word in words:
            candidate = " ".join([*current_words, word])
            if current_words and count_tokens(candidate) > max_tokens:
                pieces.append(" ".join(current_words))
                current_words = [word]
            else:
                current_words.append(word)
        if current_words:
            pieces.append(" ".join(current_words))
        return pieces

    chunks: list[str] = []
    buf: list[str] = []
    for sentence in sentences:
        if count_tokens(sentence) > max_tokens:
            if buf:
                chunks.append(" ".join(buf))
                buf = []
            chunks.extend(_split_oversized_text(sentence, max_tokens=max_tokens))
            continue
        candidate = " ".join([*buf, sentence])
        if buf and count_tokens(candidate) > max_tokens:
            chunks.append(" ".join(buf))
            buf = [sentence]
        else:
            buf.append(sentence)
    if buf:
        chunks.append(" ".join(buf))
    return chunks


def _extract_tail_overlap(text: str, *, min_tokens: int, max_tokens: int) -> str:
    """Extract trailing sentence(s) in ``[min_tokens, max_tokens]`` for chapter overlap."""
    if max_tokens <= 0 or not text.strip():
        return ""

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text.strip()) if s.strip()]
    if not sentences:
        return ""

    selected: list[str] = []
    for sentence in reversed(sentences):
        candidate = " ".join([sentence, *selected])
        tok = count_tokens(candidate)
        if tok > max_tokens:
            if not selected:
                # Take the trailing words up to max_tokens if the last sentence alone is too long.
                words = sentence.split()
                tail_words: list[str] = []
                for word in reversed(words):
                    cand_words = " ".join([word, *tail_words])
                    if count_tokens(cand_words) > max_tokens:
                        break
                    tail_words.insert(0, word)
                return " ".join(tail_words)
            break
        selected.insert(0, sentence)
        if tok >= min_tokens:
            break

    return " ".join(selected)


def chunk_bibliography_document(
    parsed: ParsedDocument,
    *,
    work_title: str,
    author: str | None = None,
    config: ChunkingConfig | None = None,
) -> list[BibliographyChunkDraft]:
    """Split a parsed bibliographic document into structure-aware chunks for scholia indexing.

    Args:
        parsed (ParsedDocument): Structured output from ``DocumentParser.parse``.
        work_title (str): Canonical work title (or filename fallback) attached to each chunk.
        author (str | None, optional): Optional author name attached to each chunk.
        config (ChunkingConfig | None, optional): Token window and overlap bounds override.
            Defaults to canonical spec defaults (400-600 target, 80 floor, 700 cap, 60-80 overlap).

    Returns:
        list[BibliographyChunkDraft]: Ordered list of bibliographic chunks ready for PostgreSQL
            and Qdrant dual storage.
    """
    cfg = config if config is not None else ChunkingConfig()
    resolved_title = work_title.strip() or "Documento sem título"

    all_blocks: list[_StructuralBlock] = []
    running_chapter: str | None = None
    running_section: str | None = None

    for page in parsed.pages:
        if not page.markdown.strip():
            continue
        toc_chapter, toc_section = _toc_state_for_page(parsed.toc, page.page_number)
        if toc_chapter is not None:
            running_chapter = toc_chapter
            if toc_section is not None:
                running_section = toc_section
        elif toc_section is not None:
            running_section = toc_section

        page_blocks, running_chapter, running_section = _parse_page_into_blocks(
            page.markdown,
            page_number=page.page_number,
            initial_chapter=running_chapter,
            initial_section=running_section,
        )
        all_blocks.extend(page_blocks)

    if not all_blocks:
        return []

    # Expand oversized blocks (> hard_max) while keeping atomic tables/LaTeX <= hard_max intact.
    normalized_blocks: list[_StructuralBlock] = []
    for blk in all_blocks:
        blk_tokens = count_tokens(blk.text)
        if blk_tokens <= cfg.hard_max_tokens:
            normalized_blocks.append(blk)
            continue
        for sub_text in _split_oversized_text(blk.text, max_tokens=cfg.target_max_tokens):
            normalized_blocks.append(
                _StructuralBlock(
                    text=sub_text,
                    chapter=blk.chapter,
                    section=blk.section,
                    page_number=blk.page_number,
                    is_atomic=False,
                )
            )

    # Group contiguous runs by chapter so overlap and merging NEVER cross chapter boundaries.
    chapter_groups: list[list[_StructuralBlock]] = []
    for blk in normalized_blocks:
        if not chapter_groups or chapter_groups[-1][0].chapter != blk.chapter:
            chapter_groups.append([blk])
        else:
            chapter_groups[-1].append(blk)

    assembled: list[_MutableChunk] = []

    for group in chapter_groups:
        chapter_chunks: list[_MutableChunk] = []
        current: _MutableChunk | None = None

        for blk in group:
            blk_tokens = count_tokens(blk.text)
            if current is None:
                current = _MutableChunk(
                    parts=[blk.text],
                    chapter=blk.chapter,
                    section=blk.section,
                    page_start=blk.page_number,
                    page_end=blk.page_number,
                )
                continue

            current_tokens = count_tokens(current.content)
            candidate_tokens = current_tokens + blk_tokens
            # Keep atomic tables/LaTeX whole if adding them exceeds target_max_tokens by flushing
            # the current chunk first (provided current already meets hard_min_tokens).
            exceeds_target = candidate_tokens > cfg.target_max_tokens and (
                current_tokens >= cfg.target_min_tokens
                or (blk.is_atomic and current_tokens >= cfg.hard_min_tokens)
            )
            exceeds_hard = candidate_tokens > cfg.hard_max_tokens

            if exceeds_target or exceeds_hard:
                chapter_chunks.append(current)
                overlap_text = _extract_tail_overlap(
                    current.content,
                    min_tokens=cfg.overlap_min_tokens,
                    max_tokens=cfg.overlap_max_tokens,
                )
                if (
                    overlap_text
                    and (count_tokens(overlap_text) + blk_tokens) <= cfg.hard_max_tokens
                ):
                    current = _MutableChunk(
                        parts=[overlap_text, blk.text],
                        chapter=blk.chapter,
                        section=blk.section or current.section,
                        page_start=min(current.page_end, blk.page_number),
                        page_end=blk.page_number,
                    )
                else:
                    current = _MutableChunk(
                        parts=[blk.text],
                        chapter=blk.chapter,
                        section=blk.section,
                        page_start=blk.page_number,
                        page_end=blk.page_number,
                    )
            else:
                current.parts.append(blk.text)
                if blk.section is not None:
                    current.section = blk.section
                current.page_start = min(current.page_start, blk.page_number)
                current.page_end = max(current.page_end, blk.page_number)

        if current is not None:
            chapter_chunks.append(current)

        # Merge undersized trailing chunk (< hard_min) into the previous chunk in the same chapter.
        if len(chapter_chunks) >= 2:
            tail = chapter_chunks[-1]
            prev = chapter_chunks[-2]
            if count_tokens(tail.content) < cfg.hard_min_tokens:
                # Append only non-overlapping tail parts if overlap was prepended.
                tail_new_parts = tail.parts[1:] if len(tail.parts) > 1 else tail.parts
                merged_text = "\n\n".join([prev.content, *tail_new_parts]).strip()
                if count_tokens(merged_text) <= cfg.hard_max_tokens:
                    prev.parts = [merged_text]
                    prev.page_end = max(prev.page_end, tail.page_end)
                    chapter_chunks.pop()

        assembled.extend(chapter_chunks)

    drafts: list[BibliographyChunkDraft] = []
    for idx, chunk in enumerate(assembled):
        content = chunk.content
        if not content:
            continue
        token_count = max(1, count_tokens(content))
        drafts.append(
            BibliographyChunkDraft(
                chunk_index=idx,
                content=content,
                content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                token_count=token_count,
                work_title=resolved_title,
                author=author,
                chapter=chunk.chapter,
                section=chunk.section,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
            )
        )

    return drafts
