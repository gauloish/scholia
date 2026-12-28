"""Pydantic v2 request and response schemas for past-exam question curation (RF-07).

Implements Section 2.5 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from scholia.db.models.document import PastQuestion

PastQuestionType = Literal["multiple_choice", "true_false"]


class PastQuestionOption(BaseModel):
    """Single multiple-choice option stored inside ``past_questions.options_json``.

    Attributes:
        label (str): Uppercase option letter ``A`` through ``E``.
        text (str): Option statement text in Markdown/LaTeX.
    """

    label: str = Field(pattern=r"^[A-E]$")
    text: str = Field(min_length=1)


class PastQuestionRead(BaseModel):
    """Canonical representation of an extracted past-exam question with topic links.

    Attributes:
        id (UUID): Past question UUID (matches Qdrant ``point_id`` 1:1).
        exam_id (UUID): Owning exam UUID.
        document_id (UUID): Source ``past_exam`` document UUID.
        question_number (str | None): Original booklet question number.
        question_type (PastQuestionType): ``multiple_choice`` or ``true_false``.
        stem (str): Complete self-contained question stem.
        options (list[PastQuestionOption]): Ordered options (empty for ``true_false``).
        correct_answer (str | None): Official answer (``A``-``E``, ``TRUE``, ``FALSE``, or
            ``None``).
        board (str | None): Examination board (e.g., ``FGV``, ``Cebraspe``).
        exam_year (int | None): Exam administration year.
        page_number (int | None): 1-based page number where the question starts.
        has_visual_dependency (bool): Whether the item relies on an external figure/chart.
        derived_image_keys (list[str]): Storage keys of derived figures extracted from its page.
        is_active (bool): Whether this item is eligible for few-shot retrieval.
        topic_ids (list[UUID]): Linked syllabus topic UUIDs.
        created_at (datetime): Creation timestamp in UTC.
        updated_at (datetime): Last update timestamp in UTC.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    exam_id: UUID
    document_id: UUID
    question_number: str | None
    question_type: PastQuestionType
    stem: str
    options: list[PastQuestionOption]
    correct_answer: str | None
    board: str | None
    exam_year: int | None
    page_number: int | None
    has_visual_dependency: bool
    derived_image_keys: list[str]
    is_active: bool
    topic_ids: list[UUID]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_question(
        cls,
        question: PastQuestion,
        topic_ids: list[UUID],
    ) -> PastQuestionRead:
        """Build ``PastQuestionRead`` from a ``PastQuestion`` ORM row and linked topic IDs.

        Args:
            question (PastQuestion): Loaded ORM instance.
            topic_ids (list[UUID]): Syllabus topic UUIDs associated via ``past_question_topics``.

        Returns:
            PastQuestionRead: Serialized past question response.
        """
        q_type: PastQuestionType = (
            "true_false" if question.question_type == "true_false" else "multiple_choice"
        )
        parsed_options = [
            PastQuestionOption.model_validate(item) for item in (question.options_json or [])
        ]
        return cls(
            id=question.id,
            exam_id=question.exam_id,
            document_id=question.document_id,
            question_number=question.question_number,
            question_type=q_type,
            stem=question.stem,
            options=parsed_options,
            correct_answer=question.correct_answer,
            board=question.board,
            exam_year=question.exam_year,
            page_number=question.page_number,
            has_visual_dependency=question.has_visual_dependency,
            derived_image_keys=list(question.derived_image_keys or []),
            is_active=question.is_active,
            topic_ids=list(topic_ids),
            created_at=question.created_at,
            updated_at=question.updated_at,
        )


class PastQuestionUpdate(BaseModel):
    """Partial curation payload updating a past-exam question and syncing Qdrant.

    Attributes:
        stem (str | None): Updated question stem.
        options (list[PastQuestionOption] | None): Updated multiple-choice options.
        correct_answer (str | None): Updated answer (``A``-``E``, ``TRUE``, ``FALSE``, or ``None``).
        topic_ids (list[UUID] | None): Complete replacement list of linked syllabus topic UUIDs.
        has_visual_dependency (bool | None): Updated visual dependency flag.
        is_active (bool | None): Active curation toggle controlling few-shot eligibility.
        board (str | None): Updated examination board label.
        exam_year (int | None): Updated exam year (``1990..2100``).
    """

    stem: str | None = Field(default=None, min_length=10)
    options: list[PastQuestionOption] | None = None
    correct_answer: str | None = Field(default=None, pattern=r"^([A-E]|TRUE|FALSE)$")
    topic_ids: list[UUID] | None = None
    has_visual_dependency: bool | None = None
    is_active: bool | None = None
    board: str | None = Field(default=None, max_length=150)
    exam_year: int | None = Field(default=None, ge=1990, le=2100)
