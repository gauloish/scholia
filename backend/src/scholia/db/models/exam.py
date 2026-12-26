"""SQLAlchemy 2.0 ORM models for exams and hierarchical syllabus topic trees."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from scholia.db.base import (
    Base,
    OwnerScopedMixin,
    QuestionFormat,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)


class Exam(UUIDPrimaryKeyMixin, OwnerScopedMixin, TimestampMixin, Base):
    """Root study exam entity storing scoring configuration and target AI generation language."""

    __tablename__ = "exams"
    __table_args__ = (
        CheckConstraint(
            "target_year IS NULL OR (target_year >= 1990 AND target_year <= 2100)",
            name="target_year_range",
        ),
        CheckConstraint(
            "default_question_format IN ('multiple_choice', 'true_false')",
            name="default_question_format_valid",
        ),
        CheckConstraint(
            "options_count IN (4, 5)",
            name="options_count_valid",
        ),
        CheckConstraint(
            "wrong_answer_penalty >= 0.00 AND wrong_answer_penalty <= 2.00",
            name="wrong_answer_penalty_range",
        ),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    institution: Mapped[str | None] = mapped_column(String(150), nullable=True)
    board: Mapped[str | None] = mapped_column(String(150), nullable=True)
    target_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    language: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pt-BR",
        server_default="pt-BR",
    )
    default_question_format: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=QuestionFormat.MULTIPLE_CHOICE.value,
        server_default=QuestionFormat.MULTIPLE_CHOICE.value,
    )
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


class SyllabusTopic(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Self-referential hierarchical syllabus node (discipline -> topic -> subtopic)."""

    __tablename__ = "syllabus_topics"
    __table_args__ = (
        CheckConstraint("depth >= 0 AND depth <= 6", name="depth_range"),
        Index("ix_syllabus_topics_tree", "exam_id", "parent_id", "order_index"),
    )

    exam_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("exams.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("syllabus_topics.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    depth: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    source_document_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="SET NULL"),
        nullable=True,
    )
