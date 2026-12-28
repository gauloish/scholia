"""Zero-token deterministic programmatic validation barrier for generated questions.

Implements Section 3.1 of ``docs/specs/06-agentic-architecture-and-llm-ops.md`` to prevent
fabricated citations, invalid option structures, orphan visual references, and duplicate stems.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from scholia.ai.agents.generator import (
    BibliographyChunkContext,
    GeneratedQuestionDraft,
)

MIN_EXCERPT_OVERLAP_RATIO = 0.60
MAX_STEM_JACCARD_SIMILARITY = 0.75

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_ORPHAN_VISUAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:observe|analise|considere|veja|olhe|examine)\s+(?:a|o|as|os)\s+"
        r"(?:figura|imagem|gr[aá]fico|diagrama|mapa|ilustra[cç][aã]o|charge|tirinha|foto|desenho)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:na|no|conforme\s+a|segundo\s+a|de\s+acordo\s+com\s+a|a\s+partir\s+da)\s+"
        r"(?:figura|imagem|gr[aá]fico|diagrama|mapa|ilustra[cç][aã]o|charge|tirinha|foto)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:figura|imagem|gr[aá]fico|diagrama|mapa|ilustra[cç][aã]o|charge|tirinha)\s+"
        r"(?:abaixo|acima|a\s+seguir|apresentad[ao]|exibid[ao]|mostrad[ao])\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:see|observe|inspect|refer\s+to|according\s+to|in)\s+the\s+"
        r"(?:figure|image|chart|graph|diagram|illustration|map)\s*(?:below|above)?\b",
        re.IGNORECASE,
    ),
)


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """Single deterministic validation defect returned by ``ProgrammaticQuestionValidator``.

    Attributes:
        field (str): Draft field that failed validation (``citations``, ``options``, ``stem``...).
        code (str): Machine-readable defect code (e.g., ``"fabricated_excerpt"``).
        message (str): Actionable feedback message forwarded to the next generator round.
    """

    field: str
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Aggregate result of running all 5 programmatic checks on a candidate draft.

    Attributes:
        valid (bool): ``True`` when zero deterministic issues were detected.
        issues (list[ValidationIssue]): Ordered list of blocking defects.
    """

    valid: bool
    issues: list[ValidationIssue] = field(default_factory=list)

    def to_feedback_messages(self) -> list[str]:
        """Format issues as actionable strings for ``QuestionGenerationInput.refinement_feedback``.

        Returns:
            list[str]: Human-readable instructions referencing each violated rule.
        """
        return [f"[Validator {item.code} - {item.field}] {item.message}" for item in self.issues]


def _normalize_tokens(text: str) -> list[str]:
    """Apply NFKC + accent folding + lowercase and extract alphanumeric word tokens."""
    normalized = unicodedata.normalize("NFKC", text)
    decomposed = unicodedata.normalize("NFKD", normalized)
    ascii_folded = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    return _TOKEN_RE.findall(ascii_folded)


def compute_excerpt_overlap(quoted_excerpt: str, chunk_content: str) -> float:
    """Compute multiset lexical token overlap of ``quoted_excerpt`` inside ``chunk_content``.

    Using multiset intersection (``Counter``) ensures repeated tokens in ``quoted_excerpt``
    cannot inflate the overlap score beyond their true occurrence in the source chunk.

    Args:
        quoted_excerpt (str): Excerpt claimed by ``QuestionGeneratorAgent``.
        chunk_content (str): Ground-truth text stored in ``document_chunks.content``.

    Returns:
        float: Overlap ratio in ``[0.0, 1.0]`` (must be ``>= 0.60`` to pass validation).
    """
    excerpt_tokens = _normalize_tokens(quoted_excerpt)
    if not excerpt_tokens:
        return 0.0
    chunk_tokens = _normalize_tokens(chunk_content)
    if not chunk_tokens:
        return 0.0

    excerpt_counts = Counter(excerpt_tokens)
    chunk_counts = Counter(chunk_tokens)
    matched = sum(min(count, chunk_counts[token]) for token, count in excerpt_counts.items())
    return matched / len(excerpt_tokens)


def compute_trigram_jaccard(text_a: str, text_b: str) -> float:
    """Compute word 3-gram Jaccard similarity between two normalized question stems.

    Falls back to unigram sets if either stem contains fewer than 3 alphanumeric tokens.

    Args:
        text_a (str): First question stem.
        text_b (str): Second question stem.

    Returns:
        float: Jaccard similarity in ``[0.0, 1.0]`` (must be ``< 0.75`` to pass anti-duplicity).
    """
    tokens_a = _normalize_tokens(text_a)
    tokens_b = _normalize_tokens(text_b)
    if not tokens_a or not tokens_b:
        return 0.0

    if len(tokens_a) < 3 or len(tokens_b) < 3:
        set_a: set[tuple[str, ...]] = {(tok,) for tok in tokens_a}
        set_b: set[tuple[str, ...]] = {(tok,) for tok in tokens_b}
    else:
        set_a = {tuple(tokens_a[i : i + 3]) for i in range(len(tokens_a) - 2)}
        set_b = {tuple(tokens_b[i : i + 3]) for i in range(len(tokens_b) - 2)}

    union = set_a | set_b
    if not union:
        return 0.0
    return len(set_a & set_b) / len(union)


def has_orphan_visual_reference(text: str) -> bool:
    """Return whether ``text`` references a missing figure, chart, diagram, or image.

    Args:
        text (str): Question stem or option text to inspect.

    Returns:
        bool: ``True`` if a forbidden orphan visual reference pattern matches.
    """
    return any(pattern.search(text) for pattern in _ORPHAN_VISUAL_PATTERNS)


class ProgrammaticQuestionValidator:
    """Zero-token deterministic validator executed before and after ``QuestionCriticAgent``."""

    def __init__(
        self,
        *,
        min_excerpt_overlap: float = MIN_EXCERPT_OVERLAP_RATIO,
        max_stem_jaccard: float = MAX_STEM_JACCARD_SIMILARITY,
    ) -> None:
        """Initialize deterministic validation thresholds.

        Args:
            min_excerpt_overlap (float, optional): Minimum lexical token overlap between
                ``quoted_excerpt`` and source chunk content. Defaults to ``0.60``.
            max_stem_jaccard (float, optional): Maximum allowed word 3-gram Jaccard similarity
                against previously approved stems. Defaults to ``0.75``.
        """
        self._min_excerpt_overlap = min_excerpt_overlap
        self._max_stem_jaccard = max_stem_jaccard

    def validate(
        self,
        draft: GeneratedQuestionDraft,
        *,
        expected_format: Literal["multiple_choice", "true_false"],
        expected_options_count: int,
        retrieved_chunks_by_id: Mapping[UUID, BibliographyChunkContext],
        active_exam_chunk_ids: set[UUID] | None = None,
        existing_stems: Sequence[str] = (),
    ) -> ValidationResult:
        """Run all 5 deterministic anti-hallucination and structural integrity checks.

        Args:
            draft (GeneratedQuestionDraft): Candidate question emitted by generator.
            expected_format (Literal["multiple_choice", "true_false"]): Requested question format.
            expected_options_count (int): Expected option count for ``multiple_choice`` (4 or 5).
            retrieved_chunks_by_id (Mapping[UUID, BibliographyChunkContext]): Chunks retrieved
                and injected into this generation slot.
            active_exam_chunk_ids (set[UUID] | None, optional): Set of active ``document_chunks.id``
                verified in PostgreSQL for the same ``exam_id``. When omitted, defaults to keys of
                ``retrieved_chunks_by_id``.
            existing_stems (Sequence[str], optional): Stems already approved in this simulation.

        Returns:
            ValidationResult: Validity boolean and any deterministic defects found.
        """
        issues: list[ValidationIssue] = []
        verified_db_ids = (
            active_exam_chunk_ids
            if active_exam_chunk_ids is not None
            else set(retrieved_chunks_by_id.keys())
        )

        # 1. & 2. Citation chunk_id integrity (RNF-02) + >= 60% quoted_excerpt lexical overlap
        if not draft.citations:
            issues.append(
                ValidationIssue(
                    field="citations",
                    code="missing_citations",
                    message="Question must include at least one verifiable bibliographic citation.",
                )
            )
        else:
            for idx, citation in enumerate(draft.citations):
                if citation.chunk_id not in retrieved_chunks_by_id:
                    issues.append(
                        ValidationIssue(
                            field="citations",
                            code="chunk_not_in_retrieved_context",
                            message=(
                                f"Citation #{idx + 1} references chunk_id '{citation.chunk_id}' "
                                "which was not part of the retrieved chunks for this step. "
                                "Copy an exact UUID from [CHUNK_ID: ...]."
                            ),
                        )
                    )
                    continue

                if citation.chunk_id not in verified_db_ids:
                    issues.append(
                        ValidationIssue(
                            field="citations",
                            code="chunk_not_active_in_exam_db",
                            message=(
                                f"Citation #{idx + 1} references chunk_id '{citation.chunk_id}' "
                                "which is not active in PostgreSQL for this exam."
                            ),
                        )
                    )
                    continue

                source_chunk = retrieved_chunks_by_id[citation.chunk_id]
                overlap = compute_excerpt_overlap(citation.quoted_excerpt, source_chunk.content)
                if overlap < self._min_excerpt_overlap:
                    issues.append(
                        ValidationIssue(
                            field="citations",
                            code="fabricated_excerpt",
                            message=(
                                f"Citation #{idx + 1} for chunk '{citation.chunk_id}' has only "
                                f"{overlap * 100:.0f}% lexical overlap with the source chunk "
                                f"(minimum required: {self._min_excerpt_overlap * 100:.0f}%). "
                                "Quote a verbatim passage directly from the chunk text."
                            ),
                        )
                    )

        # 3. Question format, option cardinality/labels, and answer key integrity
        if draft.question_type != expected_format:
            issues.append(
                ValidationIssue(
                    field="question_type",
                    code="format_mismatch",
                    message=(
                        f"Expected question_type='{expected_format}', got '{draft.question_type}'."
                    ),
                )
            )

        option_labels = [opt.label for opt in draft.options]
        if expected_format == "multiple_choice":
            expected_labels = [chr(ord("A") + i) for i in range(expected_options_count)]
            if len(option_labels) != expected_options_count or option_labels != expected_labels:
                issues.append(
                    ValidationIssue(
                        field="options",
                        code="invalid_option_labels",
                        message=(
                            f"Multiple-choice questions require exact ordered labels "
                            f"{expected_labels}, got {option_labels}."
                        ),
                    )
                )
            if draft.correct_answer not in expected_labels:
                issues.append(
                    ValidationIssue(
                        field="correct_answer",
                        code="invalid_correct_answer",
                        message=(
                            f"correct_answer '{draft.correct_answer}' must be one of "
                            f"{expected_labels}."
                        ),
                    )
                )
        else:
            if draft.correct_answer not in {"TRUE", "FALSE"}:
                issues.append(
                    ValidationIssue(
                        field="correct_answer",
                        code="invalid_correct_answer",
                        message=(
                            f"true_false question requires correct_answer in {{'TRUE', 'FALSE'}}, "
                            f"got '{draft.correct_answer}'."
                        ),
                    )
                )
            if len(option_labels) != 2 or set(option_labels) != {"TRUE", "FALSE"}:
                issues.append(
                    ValidationIssue(
                        field="options",
                        code="invalid_true_false_options",
                        message=(
                            "true_false questions must provide exactly 2 option explanations "
                            f"labeled 'TRUE' and 'FALSE', got {option_labels}."
                        ),
                    )
                )

        # 4. Orphan visual reference ban
        if has_orphan_visual_reference(draft.stem):
            issues.append(
                ValidationIssue(
                    field="stem",
                    code="orphan_visual_reference",
                    message=(
                        "Stem references a figure, chart, diagram, or image that is not provided. "
                        "Rewrite the question to be 100% self-contained in text/Markdown/LaTeX."
                    ),
                )
            )
        for opt in draft.options:
            if has_orphan_visual_reference(opt.text):
                issues.append(
                    ValidationIssue(
                        field="options",
                        code="orphan_visual_reference",
                        message=(
                            f"Option '{opt.label}' references a missing figure/chart/image. "
                            "Remove all visual references."
                        ),
                    )
                )

        # 5. Intra-simulation anti-duplicity (word 3-gram Jaccard < 0.75)
        for prev_idx, prev_stem in enumerate(existing_stems):
            similarity = compute_trigram_jaccard(draft.stem, prev_stem)
            if similarity >= self._max_stem_jaccard:
                issues.append(
                    ValidationIssue(
                        field="stem",
                        code="duplicate_stem",
                        message=(
                            f"Stem is too similar (3-gram Jaccard={similarity:.2f} >= "
                            f"{self._max_stem_jaccard:.2f}) to approved question #{prev_idx + 1}. "
                            "Author a genuinely distinct scenario and wording."
                        ),
                    )
                )
                break

        return ValidationResult(valid=not issues, issues=issues)
