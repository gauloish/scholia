"""Pydantic schemas for exam CRUD, summary metrics, and bibliographic coverage reporting.

Implements the exam API contracts defined in ``docs/specs/04-api-and-frontend-contract.md``
(Sections 2.2 and 3) and ``docs/specs/01-product-requirements.md`` (``RF-01``).
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from scholia.db.base import QuestionFormat

BCP47_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")

_NON_NULLABLE_UPDATE_FIELDS: tuple[str, ...] = (
    "name",
    "language",
    "default_question_format",
    "options_count",
    "wrong_answer_penalty",
    "allow_blank",
)


def _validate_non_empty_name(value: str) -> str:
    """Strip surrounding whitespace and ensure an exam name has at least 2 characters.

    Args:
        value (str): Raw exam name provided by the client.

    Returns:
        str: Trimmed non-empty exam name.

    Raises:
        ValueError: If the trimmed name has fewer than 2 characters.
    """
    trimmed = value.strip()
    if len(trimmed) < 2:
        raise ValueError("Exam name must contain at least 2 non-whitespace characters.")
    return trimmed


def _validate_bcp47_language(value: str) -> str:
    """Validate that an exam target language string is a well-formed BCP 47 tag.

    Args:
        value (str): Raw BCP 47 language code (e.g., ``pt-BR`` or ``en-US``).

    Returns:
        str: Trimmed validated BCP 47 language tag.

    Raises:
        ValueError: If ``value`` does not match the allowed BCP 47 pattern.
    """
    trimmed = value.strip()
    if not BCP47_LANGUAGE_RE.match(trimmed):
        raise ValueError("Language must be a valid BCP 47 tag such as 'pt-BR' or 'en-US'.")
    return trimmed


class ExamCreate(BaseModel):
    """Payload to create a new study exam configuration.

    Attributes:
        name (str): Display name of the exam (2-200 characters).
        description (str | None): Optional free-text description of the exam.
        institution (str | None): Optional institution, agency, or certifying body.
        board (str | None): Optional examination board (e.g., Cebraspe, FGV, AWS).
        target_year (int | None): Optional target exam year (``1990..2100``).
        language (str): BCP 47 target language for AI-generated content. Defaults to ``"pt-BR"``.
        default_question_format (QuestionFormat): Default objective question format.
        options_count (Literal[4, 5]): Option count for ``multiple_choice`` questions.
        wrong_answer_penalty (Decimal): Penalty applied to wrong ``true_false`` answers
            (``0.00..2.00``).
        allow_blank (bool): Whether unanswered questions are permitted without penalty.
    """

    name: str = Field(min_length=2, max_length=200)
    description: str | None = None
    institution: str | None = Field(default=None, max_length=150)
    board: str | None = Field(default=None, max_length=150)
    target_year: int | None = Field(default=None, ge=1990, le=2100)
    language: str = Field(default="pt-BR", min_length=2, max_length=16)
    default_question_format: QuestionFormat = QuestionFormat.MULTIPLE_CHOICE
    options_count: Literal[4, 5] = 5
    wrong_answer_penalty: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        le=Decimal("2.00"),
    )
    allow_blank: bool = True

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        """Trim and validate ``name`` length after stripping whitespace."""
        return _validate_non_empty_name(value)

    @field_validator("language")
    @classmethod
    def check_language(cls, value: str) -> str:
        """Validate ``language`` as a BCP 47 tag."""
        return _validate_bcp47_language(value)


class ExamUpdate(BaseModel):
    """Partial update payload for ``PATCH /api/v1/exams/{exam_id}``.

    Nullable metadata fields (``description``, ``institution``, ``board``, ``target_year``)
    can be explicitly cleared by passing ``null``. Required non-nullable fields reject ``null``.

    Attributes:
        name (str | None): Updated exam name (2-200 characters).
        description (str | None): Updated or cleared exam description.
        institution (str | None): Updated or cleared institution name.
        board (str | None): Updated or cleared exam board.
        target_year (int | None): Updated or cleared target year (``1990..2100``).
        language (str | None): Updated BCP 47 language code.
        default_question_format (QuestionFormat | None): Updated default question format.
        options_count (Literal[4, 5] | None): Updated multiple-choice options count.
        wrong_answer_penalty (Decimal | None): Updated wrong-answer penalty (``0.00..2.00``).
        allow_blank (bool | None): Updated blank-answer policy.
    """

    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = None
    institution: str | None = Field(default=None, max_length=150)
    board: str | None = Field(default=None, max_length=150)
    target_year: int | None = Field(default=None, ge=1990, le=2100)
    language: str | None = Field(default=None, min_length=2, max_length=16)
    default_question_format: QuestionFormat | None = None
    options_count: Literal[4, 5] | None = None
    wrong_answer_penalty: Decimal | None = Field(
        default=None,
        ge=Decimal("0.00"),
        le=Decimal("2.00"),
    )
    allow_blank: bool | None = None

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str | None) -> str | None:
        """Trim and validate ``name`` when provided."""
        if value is None:
            return None
        return _validate_non_empty_name(value)

    @field_validator("language")
    @classmethod
    def check_language(cls, value: str | None) -> str | None:
        """Validate ``language`` as a BCP 47 tag when provided."""
        if value is None:
            return None
        return _validate_bcp47_language(value)

    @model_validator(mode="after")
    def reject_null_on_required_fields(self) -> ExamUpdate:
        """Reject explicit ``null`` values for non-nullable exam configuration columns.

        Returns:
            ExamUpdate: Validated partial update payload.

        Raises:
            ValueError: If any non-nullable field is explicitly provided as ``None``.
        """
        for field_name in _NON_NULLABLE_UPDATE_FIELDS:
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Field '{field_name}' cannot be null.")
        return self


class ExamSummaryStats(BaseModel):
    """Aggregated counts and simulation accuracy displayed on exam cards and overviews.

    Attributes:
        topic_count (int): Total syllabus topic nodes belonging to the exam.
        document_count (int): Total uploaded documents attached to the exam.
        completed_simulation_count (int): Count of simulations in ``completed`` status.
        average_accuracy_pct (Decimal | None): Mean percentage across completed simulations
            (``0.00..100.00``), or ``None`` when no simulation has been completed yet.
    """

    topic_count: int = Field(default=0, ge=0)
    document_count: int = Field(default=0, ge=0)
    completed_simulation_count: int = Field(default=0, ge=0)
    average_accuracy_pct: Decimal | None = None


class ExamCoverageSummary(BaseModel):
    """Bibliographic coverage summary reported on ``GET /api/v1/exams/{exam_id}``.

    Attributes:
        total_topics (int): Total syllabus topic nodes in the exam tree.
        covered_topics (int): Topics having at least one active bibliography chunk directly
            or within their descendant subtree.
        uncovered_topics (int): Topics lacking active bibliography coverage.
        active_chunk_count (int): Total active bibliographic chunks indexed for the exam.
        active_past_question_count (int): Total active past-exam questions indexed for the exam.
        coverage_ratio_pct (Decimal): Percentage of covered syllabus topics (``0.00..100.00``).
    """

    total_topics: int = Field(default=0, ge=0)
    covered_topics: int = Field(default=0, ge=0)
    uncovered_topics: int = Field(default=0, ge=0)
    active_chunk_count: int = Field(default=0, ge=0)
    active_past_question_count: int = Field(default=0, ge=0)
    coverage_ratio_pct: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))


class ExamRead(BaseModel):
    """Canonical representation of a persisted study exam.

    Attributes:
        id (UUID): Unique exam identifier.
        name (str): Exam display name.
        description (str | None): Optional description.
        institution (str | None): Optional institution or certifying body.
        board (str | None): Optional exam board.
        target_year (int | None): Optional target year.
        language (str): BCP 47 target language for AI generation.
        default_question_format (QuestionFormat): Default question format.
        options_count (Literal[4, 5]): Default option count for multiple choice.
        wrong_answer_penalty (Decimal): Penalty applied on wrong ``true_false`` answers.
        allow_blank (bool): Whether blank responses are allowed without penalty.
        created_at (datetime): UTC creation timestamp.
        updated_at (datetime): Last UTC modification timestamp.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    institution: str | None
    board: str | None
    target_year: int | None
    language: str
    default_question_format: QuestionFormat
    options_count: Literal[4, 5]
    wrong_answer_penalty: Decimal
    allow_blank: bool
    created_at: datetime
    updated_at: datetime


class ExamListItem(ExamRead):
    """Paginated exam summary returned by ``GET /api/v1/exams``.

    Attributes:
        stats (ExamSummaryStats): Aggregated counters and average completed accuracy.
    """

    stats: ExamSummaryStats


class ExamDetail(ExamRead):
    """Full exam detail returned by ``GET /api/v1/exams/{exam_id}``.

    Attributes:
        stats (ExamSummaryStats): Aggregated exam counters and accuracy summary.
        coverage (ExamCoverageSummary): Syllabus bibliographic coverage summary.
    """

    stats: ExamSummaryStats
    coverage: ExamCoverageSummary
