"""Deterministic official answer-key parser supporting CSV, Markdown tables, and raw text.

Implements Step 1 of Section 3.3 in ``docs/specs/05-ingestion-and-rag.md``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from scholia.modules.ingestion.parsers.protocol import ParsedPage

QuestionStyleHint = Literal["multiple_choice", "true_false"]

_NULL_TOKENS: frozenset[str] = frozenset({"X", "ANULADA", "ANULADO", "*", "-", "NULA", "CANCELADA"})
_TRUE_EXPLICIT: frozenset[str] = frozenset({"CERTO", "CERTA", "V", "VERDADEIRO", "TRUE"})
_FALSE_EXPLICIT: frozenset[str] = frozenset({"ERRADO", "ERRADA", "F", "FALSO", "FALSE"})
_MC_LETTERS: frozenset[str] = frozenset({"A", "B", "C", "D", "E"})
_TF_LETTERS: frozenset[str] = frozenset({"C", "E"})

_ANSWER_TOKEN_PATTERN = (
    r"(?:ANULAD[AO]|CANCELADA|NULA|CERTO|CERTA|ERRADO|ERRADA|VERDADEIRO|FALSO|TRUE|FALSE|[A-EVFX*])"
)
_PAIR_RE = re.compile(
    rf"(?:^|[\s,;|])(?:Q(?:UEST[AÃ]O)?\s*|ITEM\s*)?"
    rf"0*(\d{{1,4}})\s*[\.\)\-:,;|\t ]+\s*({_ANSWER_TOKEN_PATTERN})(?=$|[\s,;|])",
    re.IGNORECASE,
)
_TABLE_CELL_NUM_RE = re.compile(r"^0*(\d{1,4})$")
_TABLE_CELL_ANS_RE = re.compile(rf"^{_ANSWER_TOKEN_PATTERN}$", re.IGNORECASE)
_ANSWER_KEY_HEADER_RE = re.compile(
    r"\b(?:GABARITO|RESPOSTAS?\s+OFICIAIS|ANSWER\s+KEY)\b",
    re.IGNORECASE,
)


def _normalize_single_token(
    raw_token: str,
    *,
    is_true_false_mode: bool,
) -> str | None:
    """Normalize a single answer token into ``A``-``E``, ``TRUE``, ``FALSE``, or ``None``."""
    token = raw_token.strip().upper()
    if not token or token in _NULL_TOKENS:
        return None
    if token in _TRUE_EXPLICIT:
        return "TRUE"
    if token in _FALSE_EXPLICIT:
        return "FALSE"
    if is_true_false_mode:
        if token == "C":
            return "TRUE"
        if token == "E":
            return "FALSE"
    if token in _MC_LETTERS:
        return token
    return None


def _extract_horizontal_markdown_table_pairs(text: str) -> list[tuple[str, str]]:
    """Extract ``(question_number, raw_answer)`` pairs from horizontal Markdown/pipe tables.

    Handles standard Brazilian board answer keys formatted across consecutive rows such as:
    ``| 1 | 2 | 3 |`` followed by ``| A | B | C |``.
    """
    pairs: list[tuple[str, str]] = []
    table_rows: list[list[str]] = []

    for line in text.splitlines():
        stripped = line.strip()
        if "|" not in stripped:
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if not cells or all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        table_rows.append(cells)

    idx = 0
    while idx < len(table_rows) - 1:
        row_a = table_rows[idx]
        row_b = table_rows[idx + 1]
        if len(row_a) >= 2 and len(row_a) == len(row_b):
            nums_a = [_TABLE_CELL_NUM_RE.match(c) for c in row_a]
            ans_b = [_TABLE_CELL_ANS_RE.match(c) for c in row_b]
            if all(nums_a) and all(ans_b):
                for m_num, m_ans in zip(nums_a, ans_b, strict=True):
                    if m_num is not None and m_ans is not None:
                        pairs.append((m_num.group(1), m_ans.group(0).upper()))
                idx += 2
                continue
        idx += 1

    return pairs


def parse_answer_key_text(
    raw_text: str,
    *,
    question_format: QuestionStyleHint | None = None,
) -> dict[str, str | None]:
    """Parse raw answer-key text (CSV, Markdown table, or key-value lines) into canonical answers.

    Normalizes answers according to ``docs/specs/05-ingestion-and-rag.md`` (§3.3):
    - Multiple choice: ``"A"``-``"E"`` uppercase;
    - True/false (Cebraspe/Cespe): ``"C"``/``"CERTO"``/``"V"`` -> ``"TRUE"``,
      ``"E"``/``"ERRADO"``/``"F"`` -> ``"FALSE"``;
    - Annulled items: ``"X"``/``"ANULADA"``/``"*"`` -> ``None``.

    When ``question_format`` is omitted, automatically detects true/false mode if explicit
    ``CERTO``/``ERRADO``/``V``/``F`` markers appear or if every letter answer is strictly in
    ``{"C", "E"}`` (zero ``A``/``B``/``D`` entries).

    Args:
        raw_text (str): Extracted text from an answer-key file, pasted string, or exam tail.
        question_format (QuestionStyleHint | None, optional): Optional explicit exam format hint.
            Defaults to ``None`` (auto-detected).

    Returns:
        dict[str, str | None]: Mapping from normalized numeric question string (e.g., ``"1"``)
            to canonical answer (``"A"``-``"E"``, ``"TRUE"``, ``"FALSE"``, or ``None``).
    """
    if not raw_text or not raw_text.strip():
        return {}

    raw_pairs: list[tuple[str, str]] = _extract_horizontal_markdown_table_pairs(raw_text)

    if not raw_pairs:
        for line in raw_text.splitlines():
            for match in _PAIR_RE.finditer(line):
                q_num = str(int(match.group(1)))
                token = match.group(2).strip().upper()
                raw_pairs.append((q_num, token))

    if not raw_pairs:
        return {}

    if question_format == "true_false":
        is_tf = True
    elif question_format == "multiple_choice":
        is_tf = False
    else:
        tokens = {tok for _, tok in raw_pairs}
        has_explicit_tf = bool(tokens & (_TRUE_EXPLICIT | _FALSE_EXPLICIT))
        letter_tokens = tokens & _MC_LETTERS
        is_tf = has_explicit_tf or (bool(letter_tokens) and letter_tokens <= _TF_LETTERS)

    normalized: dict[str, str | None] = {}
    for q_num, token in raw_pairs:
        normalized[str(int(q_num))] = _normalize_single_token(
            token,
            is_true_false_mode=is_tf,
        )
    return normalized


def detect_trailing_answer_key(
    pages: Sequence[ParsedPage],
    *,
    max_tail_pages: int = 3,
    question_format: QuestionStyleHint | None = None,
) -> dict[str, str | None]:
    """Scan the final pages of an exam booklet for an embedded official answer-key section.

    Args:
        pages (Sequence[ParsedPage]): Ordered parsed pages of a ``past_exam`` document.
        max_tail_pages (int, optional): Maximum trailing pages inspected. Defaults to ``3``.
        question_format (QuestionStyleHint | None, optional): Optional explicit exam format hint.

    Returns:
        dict[str, str | None]: Parsed canonical answer key, or empty dict if none detected.
    """
    if not pages:
        return {}

    tail_pages = list(pages)[-max_tail_pages:]
    matched_sections: list[str] = []
    for page in tail_pages:
        header_match = _ANSWER_KEY_HEADER_RE.search(page.markdown)
        if header_match:
            matched_sections.append(page.markdown[header_match.start() :])

    if not matched_sections:
        return {}

    return parse_answer_key_text("\n".join(matched_sections), question_format=question_format)
