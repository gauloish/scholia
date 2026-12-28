"""Pydantic v2 schemas for simulation lifecycle, player projection, and scholia review.

Implements Section 2.6 and Section 3 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from scholia.db.models.simulation import (
    QuestionCitation,
    Simulation,
    SimulationAnswer,
    SimulationQuestion,
)
from scholia.modules.jobs.schemas import JobRead

QuestionFormatLiteral = Literal["multiple_choice", "true_false"]
DifficultyLiteral = Literal["easy", "medium", "hard", "mixed"]
ConcreteDifficultyLiteral = Literal["easy", "medium", "hard"]
SimulationStatusLiteral = Literal["generating", "ready", "in_progress", "completed", "failed"]


class SimulationCreate(BaseModel):
    """Configuration payload to enqueue an asynchronous simulation generation job.

    Attributes:
        title (str): Human-readable simulation title (2..250 characters).
        topic_ids (list[UUID]): Non-empty list of syllabus topic UUIDs to cover.
        question_count (int): Number of questions to generate (``1..50``).
        question_format (QuestionFormatLiteral | None): Optional override of the exam default.
        difficulty (DifficultyLiteral): ``easy``, ``medium``, ``hard``, or ``mixed``.
        use_past_exam_style (bool): Whether to inject active past-exam few-shot examples.
        time_limit_minutes (int | None): Optional timer limit in minutes (``1..600``).
    """

    title: str = Field(min_length=2, max_length=250)
    topic_ids: list[UUID] = Field(min_length=1)
    question_count: int = Field(ge=1, le=50)
    question_format: QuestionFormatLiteral | None = None
    difficulty: DifficultyLiteral = "mixed"
    use_past_exam_style: bool = True
    time_limit_minutes: int | None = Field(default=None, ge=1, le=600)


class SimulationAnswerPut(BaseModel):
    """Idempotent autosave payload for answering or flagging a simulation question.

    Attributes:
        selected_answer (str | None): Selected option (``A``-``E``, ``TRUE``, ``FALSE``),
            or ``None`` to clear the selection.
        flagged_for_review (bool): Whether the student flagged this question for review.
    """

    selected_answer: str | None = Field(default=None, pattern=r"^([A-E]|TRUE|FALSE)$")
    flagged_for_review: bool = False


class SimulationAnswerRead(BaseModel):
    """Persisted student answer state returned by ``PUT /simulations/{id}/answers/{qid}``.

    Attributes:
        question_id (UUID): Target simulation question UUID.
        selected_answer (str | None): Currently saved answer or ``None`` if blank.
        flagged_for_review (bool): Review flag state.
        answered_at (datetime): Last update timestamp in UTC.
    """

    question_id: UUID
    selected_answer: str | None
    flagged_for_review: bool
    answered_at: datetime

    @classmethod
    def from_orm_answer(cls, answer: SimulationAnswer) -> SimulationAnswerRead:
        """Build ``SimulationAnswerRead`` from a ``SimulationAnswer`` ORM row."""
        return cls(
            question_id=answer.simulation_question_id,
            selected_answer=answer.selected_answer,
            flagged_for_review=answer.flagged_for_review,
            answered_at=answer.answered_at,
        )


class QuestionCitationRead(BaseModel):
    """Verifiable bibliographic scholium citation exposed strictly after submission.

    Attributes:
        id (UUID): Citation UUID.
        chunk_id (UUID | None): Backing ``document_chunks.id`` (``None`` if book was deleted).
        source_available (bool): ``True`` while ``chunk_id`` still points to an active chunk.
        option_label (str | None): Option supported by this citation, or ``"GENERAL"``.
        quoted_excerpt (str): Verified literal excerpt quoted from the bibliographic source.
        work_title (str): Immutable snapshot of the cited work title.
        author (str | None): Immutable snapshot of the cited author.
        chapter (str | None): Immutable snapshot of the cited chapter.
        section (str | None): Immutable snapshot of the cited section.
        page_start (int | None): Immutable snapshot of the start page.
        page_end (int | None): Immutable snapshot of the end page.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    chunk_id: UUID | None
    source_available: bool
    option_label: str | None
    quoted_excerpt: str
    work_title: str
    author: str | None
    chapter: str | None
    section: str | None
    page_start: int | None
    page_end: int | None

    @classmethod
    def from_orm_citation(cls, citation: QuestionCitation) -> QuestionCitationRead:
        """Build ``QuestionCitationRead`` from immutable ``QuestionCitation`` snapshot fields."""
        return cls(
            id=citation.id,
            chunk_id=citation.chunk_id,
            source_available=citation.chunk_id is not None,
            option_label=citation.option_label,
            quoted_excerpt=citation.quoted_excerpt,
            work_title=citation.work_title_snapshot,
            author=citation.author_snapshot,
            chapter=citation.chapter_snapshot,
            section=citation.section_snapshot,
            page_start=citation.page_start_snapshot,
            page_end=citation.page_end_snapshot,
        )


class SimulationOptionPlayer(BaseModel):
    """Sanitized option payload exposed during active execution (no explanations or keys).

    Attributes:
        label (str): Option label (``A``-``E``, ``TRUE``, or ``FALSE``).
        text (str): Option statement text in Markdown/LaTeX.
    """

    label: str
    text: str


class SimulationOptionReview(SimulationOptionPlayer):
    """Full option payload exposed exclusively after simulation submission.

    Attributes:
        explanation (str): Grounded bibliographic explanation for this option.
    """

    explanation: str


class SimulationQuestionPlayer(BaseModel):
    """Sanitized question projection exposed before simulation completion (zero answer leakage).

    Attributes:
        id (UUID): Simulation question UUID.
        topic_id (UUID | None): Linked syllabus topic UUID.
        topic_title_snapshot (str): Immutable topic title snapshot.
        order_index (int): Zero-based question order inside the simulation.
        question_type (QuestionFormatLiteral): ``multiple_choice`` or ``true_false``.
        difficulty (ConcreteDifficultyLiteral): Question difficulty level.
        stem (str): Complete question stem in Markdown/LaTeX.
        options (list[SimulationOptionPlayer]): Sanitized options without explanations.
        selected_answer (str | None): Current student selection or ``None``.
        flagged_for_review (bool): Current review flag.
    """

    id: UUID
    topic_id: UUID | None
    topic_title_snapshot: str
    order_index: int
    question_type: QuestionFormatLiteral
    difficulty: ConcreteDifficultyLiteral
    stem: str
    options: list[SimulationOptionPlayer]
    selected_answer: str | None
    flagged_for_review: bool

    @classmethod
    def from_orm_question(
        cls,
        question: SimulationQuestion,
        answer: SimulationAnswer | None,
    ) -> SimulationQuestionPlayer:
        """Project ``SimulationQuestion`` into a leak-free player representation."""
        q_type: QuestionFormatLiteral = (
            "true_false" if question.question_type == "true_false" else "multiple_choice"
        )
        diff: ConcreteDifficultyLiteral = (
            "easy"
            if question.difficulty == "easy"
            else ("hard" if question.difficulty == "hard" else "medium")
        )
        options = [
            SimulationOptionPlayer(
                label=str(opt.get("label", "")),
                text=str(opt.get("text", "")),
            )
            for opt in (question.options_json or [])
        ]
        return cls(
            id=question.id,
            topic_id=question.topic_id,
            topic_title_snapshot=question.topic_title_snapshot,
            order_index=question.order_index,
            question_type=q_type,
            difficulty=diff,
            stem=question.stem,
            options=options,
            selected_answer=answer.selected_answer if answer is not None else None,
            flagged_for_review=answer.flagged_for_review if answer is not None else False,
        )


class SimulationQuestionReview(BaseModel):
    """Complete post-submission question projection with answers, score delta, and scholia.

    Attributes:
        id (UUID): Simulation question UUID.
        topic_id (UUID | None): Linked syllabus topic UUID.
        topic_title_snapshot (str): Immutable topic title snapshot.
        order_index (int): Zero-based question order inside the simulation.
        question_type (QuestionFormatLiteral): ``multiple_choice`` or ``true_false``.
        difficulty (ConcreteDifficultyLiteral): Question difficulty level.
        stem (str): Complete question stem in Markdown/LaTeX.
        options (list[SimulationOptionReview]): Full options including per-option explanations.
        correct_answer (str): Official unique answer key.
        general_scholium (str): Synthesized bibliographic commentary.
        refinement_rounds (int): Number of critic/validator refinement loops used.
        citations (list[QuestionCitationRead]): Verifiable bibliographic source citations.
        selected_answer (str | None): Final immutable student selection or ``None``.
        flagged_for_review (bool): Review flag state.
        is_correct (bool | None): Grading outcome (``True``, ``False``, or ``None`` for blank).
        score_delta (Decimal | None): Point contribution of this question.
    """

    id: UUID
    topic_id: UUID | None
    topic_title_snapshot: str
    order_index: int
    question_type: QuestionFormatLiteral
    difficulty: ConcreteDifficultyLiteral
    stem: str
    options: list[SimulationOptionReview]
    correct_answer: str
    general_scholium: str
    refinement_rounds: int
    citations: list[QuestionCitationRead]
    selected_answer: str | None
    flagged_for_review: bool
    is_correct: bool | None
    score_delta: Decimal | None

    @classmethod
    def from_orm_question(
        cls,
        question: SimulationQuestion,
        answer: SimulationAnswer | None,
        citations: list[QuestionCitation],
    ) -> SimulationQuestionReview:
        """Project ``SimulationQuestion`` into a complete review payload with scholia."""
        q_type: QuestionFormatLiteral = (
            "true_false" if question.question_type == "true_false" else "multiple_choice"
        )
        diff: ConcreteDifficultyLiteral = (
            "easy"
            if question.difficulty == "easy"
            else ("hard" if question.difficulty == "hard" else "medium")
        )
        options = [
            SimulationOptionReview(
                label=str(opt.get("label", "")),
                text=str(opt.get("text", "")),
                explanation=str(opt.get("explanation", "")),
            )
            for opt in (question.options_json or [])
        ]
        return cls(
            id=question.id,
            topic_id=question.topic_id,
            topic_title_snapshot=question.topic_title_snapshot,
            order_index=question.order_index,
            question_type=q_type,
            difficulty=diff,
            stem=question.stem,
            options=options,
            correct_answer=question.correct_answer,
            general_scholium=question.general_scholium,
            refinement_rounds=question.refinement_rounds,
            citations=[QuestionCitationRead.from_orm_citation(c) for c in citations],
            selected_answer=answer.selected_answer if answer is not None else None,
            flagged_for_review=answer.flagged_for_review if answer is not None else False,
            is_correct=answer.is_correct if answer is not None else None,
            score_delta=answer.score_delta if answer is not None else None,
        )


class SimulationSummaryRead(BaseModel):
    """Canonical simulation summary returned in listings, creation, and start responses.

    Attributes:
        id (UUID): Simulation UUID.
        exam_id (UUID): Owning exam UUID.
        job_id (UUID | None): Generation job UUID, if retained.
        title (str): Simulation title.
        status (SimulationStatusLiteral): Lifecycle status.
        question_format (QuestionFormatLiteral): ``multiple_choice`` or ``true_false``.
        options_count (int): Option count (``4`` or ``5``).
        wrong_answer_penalty (Decimal): Penalty deducted per wrong ``true_false`` answer.
        allow_blank (bool): Whether leaving questions unanswered is permitted.
        requested_question_count (int): Configured question count.
        difficulty (DifficultyLiteral): Configured difficulty mode.
        use_past_exam_style (bool): Whether few-shot past exams were enabled.
        selected_topic_ids (list[UUID]): Selected syllabus topic UUIDs.
        time_limit_minutes (int | None): Optional timer limit in minutes.
        started_at (datetime | None): Start timestamp in UTC.
        submitted_at (datetime | None): Submission timestamp in UTC.
        elapsed_seconds (int | None): Total elapsed seconds between start and submit.
        correct_count (int | None): Correct answer count (populated when ``completed``).
        wrong_count (int | None): Wrong answer count (populated when ``completed``).
        blank_count (int | None): Blank answer count (populated when ``completed``).
        raw_score (Decimal | None): Signed raw score (populated when ``completed``).
        net_score (Decimal | None): Non-negative net score (populated when ``completed``).
        percentage (Decimal | None): Accuracy percentage (populated when ``completed``).
        created_at (datetime): Creation timestamp in UTC.
        updated_at (datetime): Last update timestamp in UTC.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    exam_id: UUID
    job_id: UUID | None
    title: str
    status: SimulationStatusLiteral
    question_format: QuestionFormatLiteral
    options_count: int
    wrong_answer_penalty: Decimal
    allow_blank: bool
    requested_question_count: int
    difficulty: DifficultyLiteral
    use_past_exam_style: bool
    selected_topic_ids: list[UUID]
    time_limit_minutes: int | None
    started_at: datetime | None
    submitted_at: datetime | None
    elapsed_seconds: int | None
    correct_count: int | None
    wrong_count: int | None
    blank_count: int | None
    raw_score: Decimal | None
    net_score: Decimal | None
    percentage: Decimal | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_simulation(cls, simulation: Simulation) -> SimulationSummaryRead:
        """Build ``SimulationSummaryRead`` from a ``Simulation`` ORM row."""
        status_val: SimulationStatusLiteral = (
            simulation.status  # type: ignore[assignment]
        )
        fmt_val: QuestionFormatLiteral = (
            "true_false" if simulation.question_format == "true_false" else "multiple_choice"
        )
        diff_val: DifficultyLiteral = (
            simulation.difficulty  # type: ignore[assignment]
        )
        return cls(
            id=simulation.id,
            exam_id=simulation.exam_id,
            job_id=simulation.job_id,
            title=simulation.title,
            status=status_val,
            question_format=fmt_val,
            options_count=simulation.options_count,
            wrong_answer_penalty=simulation.wrong_answer_penalty,
            allow_blank=simulation.allow_blank,
            requested_question_count=simulation.requested_question_count,
            difficulty=diff_val,
            use_past_exam_style=simulation.use_past_exam_style,
            selected_topic_ids=[UUID(str(tid)) for tid in (simulation.selected_topic_ids or [])],
            time_limit_minutes=simulation.time_limit_minutes,
            started_at=simulation.started_at,
            submitted_at=simulation.submitted_at,
            elapsed_seconds=simulation.elapsed_seconds,
            correct_count=simulation.correct_count,
            wrong_count=simulation.wrong_count,
            blank_count=simulation.blank_count,
            raw_score=simulation.raw_score,
            net_score=simulation.net_score,
            percentage=simulation.percentage,
            created_at=simulation.created_at,
            updated_at=simulation.updated_at,
        )


class SimulationPlayerDetail(SimulationSummaryRead):
    """State-sensitive simulation detail exposed while ``status != 'completed'``.

    Attributes:
        projection (Literal["player"]): Discriminator marking sanitized player mode.
        questions (list[SimulationQuestionPlayer]): Questions without answer keys or scholia.
    """

    projection: Literal["player"] = "player"
    questions: list[SimulationQuestionPlayer]


class SimulationReviewDetail(SimulationSummaryRead):
    """State-sensitive simulation detail exposed exclusively once ``status == 'completed'``.

    Attributes:
        projection (Literal["review"]): Discriminator marking post-submission review mode.
        questions (list[SimulationQuestionReview]): Full questions with keys and verifiable scholia.
    """

    projection: Literal["review"] = "review"
    questions: list[SimulationQuestionReview]


SimulationDetailRead = Annotated[
    SimulationPlayerDetail | SimulationReviewDetail,
    Field(discriminator="projection"),
]


class SimulationCreateResponse(BaseModel):
    """Envelope returned by ``POST /api/v1/exams/{exam_id}/simulations`` (``202 Accepted``).

    Attributes:
        simulation (SimulationSummaryRead): Newly created simulation in ``generating`` status.
        job (JobRead): Enqueued ``generate_simulation`` async job record.
    """

    simulation: SimulationSummaryRead
    job: JobRead
