"""Deterministic exam scoring engine supporting multiple-choice and Cebraspe true/false penalties.

Implements Section 3.2 of ``docs/specs/01-product-requirements.md``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID

ScoreFormat = Literal["multiple_choice", "true_false"]

SCORE_QUANT = Decimal("0.01")
ZERO_SCORE = Decimal("0.00")
ONE_POINT = Decimal("1.00")
HUNDRED = Decimal("100")


def _quantize_score(value: Decimal) -> Decimal:
    """Round a score or percentage ``Decimal`` to exactly 2 decimal places."""
    return value.quantize(SCORE_QUANT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class QuestionAnswerInput:
    """Normalized answer input pair for scoring a single simulation question.

    Attributes:
        question_id (UUID): Canonical ``simulation_questions.id``.
        correct_answer (str): Official unique answer (``A``-``E``, ``TRUE``, or ``FALSE``).
        selected_answer (str | None): User's selected answer, or ``None`` if left blank.
    """

    question_id: UUID
    correct_answer: str
    selected_answer: str | None


@dataclass(frozen=True, slots=True)
class GradedQuestionDelta:
    """Per-question grading outcome persisted back onto ``simulation_answers``.

    Attributes:
        question_id (UUID): Canonical ``simulation_questions.id``.
        selected_answer (str | None): Normalized selected answer (or ``None`` if blank).
        is_correct (bool | None): ``True`` for correct, ``False`` for wrong, ``None`` for blank.
        score_delta (Decimal): Point contribution (``+1.00``, ``0.00``, or ``-penalty``).
    """

    question_id: UUID
    selected_answer: str | None
    is_correct: bool | None
    score_delta: Decimal


@dataclass(frozen=True, slots=True)
class SimulationScoreSummary:
    """Aggregate scoring metrics computed upon immutable simulation submission.

    Attributes:
        correct_count (int): Total questions answered correctly.
        wrong_count (int): Total questions answered incorrectly.
        blank_count (int): Total questions left unanswered.
        raw_score (Decimal): Signed sum of all per-question deltas (may be negative under
            true/false penalty rules for diagnostic visibility).
        net_score (Decimal): Final non-negative net score ``max(0.00, raw_score)``.
        percentage (Decimal): Accuracy percentage ``(correct_count / total) * 100`` rounded to
            two decimal places (``0.00`` when ``total == 0``).
        graded_questions (list[GradedQuestionDelta]): Per-question grading details in order.
    """

    correct_count: int
    wrong_count: int
    blank_count: int
    raw_score: Decimal
    net_score: Decimal
    percentage: Decimal
    graded_questions: list[GradedQuestionDelta]


def score_simulation(
    answers: Sequence[QuestionAnswerInput],
    *,
    question_format: ScoreFormat,
    wrong_answer_penalty: Decimal = ZERO_SCORE,
) -> SimulationScoreSummary:
    """Grade all questions of a simulation according to ``question_format`` and penalty rules.

    Rules (``docs/specs/01-product-requirements.md`` §3.2):
    - ``multiple_choice``: correct = ``+1.00``, wrong = ``0.00``, blank = ``0.00``.
    - ``true_false``: correct = ``+1.00``, blank = ``0.00``, wrong = ``-wrong_answer_penalty``.
    - ``raw_score`` preserves signed total (including negative values for diagnostics).
    - ``net_score`` floors at ``0.00`` (``max(0.00, raw_score)``).
    - ``percentage`` is ``(correct_count / total) * 100`` rounded half-up to 2 decimal places.

    Args:
        answers (Sequence[QuestionAnswerInput]): Ordered question answer inputs for the simulation.
        question_format (ScoreFormat): ``"multiple_choice"`` or ``"true_false"``.
        wrong_answer_penalty (Decimal, optional): Non-negative deduction applied per wrong
            ``true_false`` answer (e.g., ``1.00`` for Cebraspe, ``0.50``, or ``0.00``).
            Defaults to ``Decimal("0.00")``.

    Returns:
        SimulationScoreSummary: Aggregate counts, scores, percentage, and per-question deltas.

    Raises:
        ValueError: If ``wrong_answer_penalty`` is negative.
    """
    penalty = _quantize_score(Decimal(wrong_answer_penalty))
    if penalty < ZERO_SCORE:
        raise ValueError(f"wrong_answer_penalty cannot be negative, got {penalty}.")

    correct_count = 0
    wrong_count = 0
    blank_count = 0
    raw_total = ZERO_SCORE
    graded: list[GradedQuestionDelta] = []

    for item in answers:
        selected = (
            item.selected_answer.strip().upper()
            if item.selected_answer and item.selected_answer.strip()
            else None
        )
        expected = item.correct_answer.strip().upper()

        if selected is None:
            blank_count += 1
            delta = ZERO_SCORE
            is_correct: bool | None = None
        elif selected == expected:
            correct_count += 1
            delta = ONE_POINT
            is_correct = True
        else:
            wrong_count += 1
            delta = -penalty if question_format == "true_false" else ZERO_SCORE
            is_correct = False

        raw_total += delta
        graded.append(
            GradedQuestionDelta(
                question_id=item.question_id,
                selected_answer=selected,
                is_correct=is_correct,
                score_delta=_quantize_score(delta),
            )
        )

    total = len(answers)
    raw_score = _quantize_score(raw_total)
    net_score = max(ZERO_SCORE, raw_score)
    percentage = (
        _quantize_score((Decimal(correct_count) / Decimal(total)) * HUNDRED)
        if total > 0
        else ZERO_SCORE
    )

    return SimulationScoreSummary(
        correct_count=correct_count,
        wrong_count=wrong_count,
        blank_count=blank_count,
        raw_score=raw_score,
        net_score=net_score,
        percentage=percentage,
        graded_questions=graded,
    )
