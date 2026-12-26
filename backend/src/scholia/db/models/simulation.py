"""SQLAlchemy 2.0 ORM models for simulations, generated questions, citations, and answers."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from scholia.db.base import (
    Base,
    CreatedAtMixin,
    DifficultyLevel,
    OwnerScopedMixin,
    SimulationStatus,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    utc_now,
)


class Simulation(UUIDPrimaryKeyMixin, OwnerScopedMixin, TimestampMixin, Base):
    """Configured study simulation snapshotting scoring rules and final submission metrics."""

    __tablename__ = "simulations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('generating', 'ready', 'in_progress', 'completed', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "question_format IN ('multiple_choice', 'true_false')",
            name="question_format_valid",
        ),
        CheckConstraint("options_count IN (4, 5)", name="options_count_valid"),
        CheckConstraint(
            "wrong_answer_penalty >= 0.00 AND wrong_answer_penalty <= 2.00",
            name="wrong_answer_penalty_range",
        ),
        CheckConstraint(
            "requested_question_count >= 1 AND requested_question_count <= 50",
            name="requested_question_count_range",
        ),
        CheckConstraint(
            "difficulty IN ('easy', 'medium', 'hard', 'mixed')",
            name="difficulty_valid",
        ),
        CheckConstraint(
            "time_limit_minutes IS NULL OR time_limit_minutes > 0",
            name="time_limit_positive",
        ),
    )

    exam_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("exams.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    job_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(String(250), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=SimulationStatus.GENERATING.value,
        server_default=SimulationStatus.GENERATING.value,
    )
    question_format: Mapped[str] = mapped_column(String(32), nullable=False)
    options_count: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        default=5,
        server_default="5",
    )
    wrong_answer_penalty: Mapped[Decimal] = mapped_column(
        Numeric(4, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )
    allow_blank: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
    )
    requested_question_count: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    difficulty: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=DifficultyLevel.MIXED.value,
        server_default=DifficultyLevel.MIXED.value,
    )
    use_past_exam_style: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
    )
    selected_topic_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    time_limit_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    elapsed_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    correct_count: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    wrong_count: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    blank_count: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    raw_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    net_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    percentage: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)


class SimulationQuestion(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Generated objective question belonging to a simulation with per-option scholia."""

    __tablename__ = "simulation_questions"
    __table_args__ = (
        UniqueConstraint("simulation_id", "order_index", name="uq_simulation_questions_sim_order"),
        CheckConstraint(
            "question_type IN ('multiple_choice', 'true_false')",
            name="question_type_valid",
        ),
        CheckConstraint("difficulty IN ('easy', 'medium', 'hard')", name="difficulty_valid"),
        CheckConstraint("refinement_rounds >= 0", name="refinement_rounds_non_negative"),
    )

    simulation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("simulations.id", ondelete="CASCADE"),
        nullable=False,
    )
    topic_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("syllabus_topics.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    topic_title_snapshot: Mapped[str] = mapped_column(String(300), nullable=False)
    order_index: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    question_type: Mapped[str] = mapped_column(String(32), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(16), nullable=False)
    stem: Mapped[str] = mapped_column(Text, nullable=False)
    options_json: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    correct_answer: Mapped[str] = mapped_column(String(16), nullable=False)
    general_scholium: Mapped[str] = mapped_column(Text, nullable=False)
    refinement_rounds: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        default=0,
        server_default="0",
    )


class QuestionCitation(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Verifiable bibliographic citation with immutable source snapshots for scholia.

    Database-level ``BEFORE INSERT`` trigger enforces ``chunk_id IS NOT NULL`` and matching
    ``exam_id`` at insertion time (``RNF-02``), while ``ON DELETE SET NULL`` preserves
    historical citations if the source book is deleted later.
    """

    __tablename__ = "question_citations"

    simulation_question_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "simulation_questions.id",
            ondelete="CASCADE",
            name="fk_question_citations_sim_question",
        ),
        nullable=False,
        index=True,
    )
    chunk_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("document_chunks.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    option_label: Mapped[str | None] = mapped_column(String(16), nullable=True)
    quoted_excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    work_title_snapshot: Mapped[str] = mapped_column(String(300), nullable=False)
    author_snapshot: Mapped[str | None] = mapped_column(String(200), nullable=True)
    chapter_snapshot: Mapped[str | None] = mapped_column(String(300), nullable=True)
    section_snapshot: Mapped[str | None] = mapped_column(String(300), nullable=True)
    page_start_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)


class SimulationAnswer(UUIDPrimaryKeyMixin, Base):
    """User answer draft and post-submission grading delta for a simulation question."""

    __tablename__ = "simulation_answers"
    __table_args__ = (
        UniqueConstraint(
            "simulation_id",
            "simulation_question_id",
            name="uq_simulation_answers_sim_question",
        ),
    )

    simulation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("simulations.id", ondelete="CASCADE"),
        nullable=False,
    )
    simulation_question_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "simulation_questions.id",
            ondelete="CASCADE",
            name="fk_simulation_answers_sim_question",
        ),
        nullable=False,
    )
    selected_answer: Mapped[str | None] = mapped_column(String(16), nullable=True)
    flagged_for_review: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    is_correct: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    score_delta: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    answered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )
