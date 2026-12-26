"""SQLAlchemy 2.0 ORM models for CAS files, documents, bibliographic chunks, and past questions."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from scholia.db.base import (
    Base,
    CreatedAtMixin,
    DocumentStatus,
    OwnerScopedMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)


class StoredFile(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Level-1 physical deduplication registry mapping SHA-256 hashes to CAS storage keys."""

    __tablename__ = "stored_files"
    __table_args__ = (CheckConstraint("size_bytes > 0", name="size_bytes_positive"),)

    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False, unique=True)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    mime_type: Mapped[str] = mapped_column(String(120), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)


class Document(UUIDPrimaryKeyMixin, OwnerScopedMixin, TimestampMixin, Base):
    """Level-2 logical document attached to an exam (syllabus, bibliography, or past exam)."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("exam_id", "sha256", name="uq_documents_exam_sha256"),
        CheckConstraint(
            "doc_type IN ('syllabus', 'bibliography', 'past_exam')",
            name="doc_type_valid",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'ready', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "page_range_start IS NULL OR page_range_start >= 1",
            name="page_range_start_min",
        ),
        CheckConstraint(
            "page_range_end IS NULL OR page_range_start IS NULL "
            "OR page_range_end >= page_range_start",
            name="page_range_bounds",
        ),
        Index("ix_documents_exam_type", "owner_id", "exam_id", "doc_type"),
        Index("ix_documents_exam_status", "exam_id", "status"),
    )

    exam_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("exams.id", ondelete="CASCADE"),
        nullable=False,
    )
    stored_file_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("stored_files.id", ondelete="RESTRICT"),
        nullable=False,
    )
    answer_key_file_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("stored_files.id", ondelete="RESTRICT"),
        nullable=True,
    )
    answer_key_raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    doc_type: Mapped[str] = mapped_column(String(32), nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    work_title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    author: Mapped[str | None] = mapped_column(String(200), nullable=True)
    board: Mapped[str | None] = mapped_column(String(150), nullable=True)
    exam_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    page_range_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_range_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    default_topic_ids: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=DocumentStatus.PENDING.value,
        server_default=DocumentStatus.PENDING.value,
    )
    total_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vlm_pages_used: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class DocumentChunk(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Relational ground-truth mirror of bibliographic chunks indexed in Qdrant."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_doc_index"),
        CheckConstraint("token_count > 0", name="token_count_positive"),
        Index("ix_document_chunks_exam_active", "exam_id", "is_active"),
    )

    exam_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("exams.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    work_title: Mapped[str] = mapped_column(String(300), nullable=False)
    author: Mapped[str | None] = mapped_column(String(200), nullable=True)
    chapter: Mapped[str | None] = mapped_column(String(300), nullable=True)
    section: Mapped[str | None] = mapped_column(String(300), nullable=True)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
    )


class ChunkTopic(Base):
    """Many-to-many association linking bibliographic chunks to syllabus topics."""

    __tablename__ = "chunk_topics"
    __table_args__ = (
        CheckConstraint("source IN ('manual', 'auto')", name="source_valid"),
        Index("ix_chunk_topics_topic_id", "topic_id"),
    )

    chunk_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("document_chunks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    topic_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("syllabus_topics.id", ondelete="CASCADE"),
        primary_key=True,
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    similarity_score: Mapped[float | None] = mapped_column(Float, nullable=True)


class PastQuestion(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Atomic past-exam question mirrored 1:1 with Qdrant for stylistic few-shot retrieval."""

    __tablename__ = "past_questions"
    __table_args__ = (
        CheckConstraint(
            "question_type IN ('multiple_choice', 'true_false')",
            name="question_type_valid",
        ),
    )

    exam_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("exams.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    question_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    question_type: Mapped[str] = mapped_column(String(32), nullable=False)
    stem: Mapped[str] = mapped_column(Text, nullable=False)
    options_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    correct_answer: Mapped[str | None] = mapped_column(String(16), nullable=True)
    board: Mapped[str | None] = mapped_column(String(150), nullable=True)
    exam_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    has_visual_dependency: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    derived_image_keys: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
    )


class PastQuestionTopic(Base):
    """Many-to-many association linking past exam questions to syllabus topics."""

    __tablename__ = "past_question_topics"
    __table_args__ = (
        CheckConstraint("source IN ('manual', 'auto')", name="source_valid"),
        Index("ix_past_question_topics_topic_id", "topic_id"),
    )

    past_question_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("past_questions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    topic_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("syllabus_topics.id", ondelete="CASCADE"),
        primary_key=True,
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
