"""Declarative SQLAlchemy 2.0 base, Alembic naming conventions, mixins, and domain enums.

Implements the PostgreSQL modeling conventions defined in
``docs/specs/03-data-storage-and-async.md`` (Section 1).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION: dict[str, str] = {
    "pk": "pk_%(table_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
}


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp.

    Returns:
        datetime: Current ``datetime`` bound to ``datetime.UTC``.
    """
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Shared SQLAlchemy declarative base configured with deterministic constraint names."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UUIDPrimaryKeyMixin:
    """Mixin providing a UUID v4 primary key column named ``id``."""

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=func.gen_random_uuid(),
    )


class CreatedAtMixin:
    """Mixin providing an immutable UTC ``created_at`` timestamp column."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )


class TimestampMixin(CreatedAtMixin):
    """Mixin providing UTC ``created_at`` and ``updated_at`` audit columns."""

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
    )


class OwnerScopedMixin:
    """Mixin providing a mandatory indexed ``owner_id`` column for tenant isolation."""

    owner_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=False,
        index=True,
    )


class QuestionFormat(StrEnum):
    """Supported objective question formats in the MVP."""

    MULTIPLE_CHOICE = "multiple_choice"
    TRUE_FALSE = "true_false"


class DocType(StrEnum):
    """Canonical source document types driving specialized ingestion pipelines."""

    SYLLABUS = "syllabus"
    BIBLIOGRAPHY = "bibliography"
    PAST_EXAM = "past_exam"


class DocumentStatus(StrEnum):
    """Consolidated document ingestion lifecycle statuses."""

    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class TopicLinkSource(StrEnum):
    """Origin of a topic link assigned to a document chunk or past question."""

    MANUAL = "manual"
    AUTO = "auto"


class SimulationStatus(StrEnum):
    """Lifecycle states of an asynchronous study simulation."""

    GENERATING = "generating"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class DifficultyLevel(StrEnum):
    """Simulation-level target difficulty selection."""

    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"
    MIXED = "mixed"


class QuestionDifficulty(StrEnum):
    """Individual generated question difficulty classification."""

    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class JobType(StrEnum):
    """Canonical asynchronous job types executed by the PostgreSQL SKIP LOCKED worker."""

    INGEST_SYLLABUS = "ingest_syllabus"
    INGEST_BIBLIOGRAPHY = "ingest_bibliography"
    INGEST_PAST_EXAM = "ingest_past_exam"
    GENERATE_SIMULATION = "generate_simulation"
    REINDEX_EMBEDDINGS = "reindex_embeddings"


class JobStatus(StrEnum):
    """State-machine statuses for background jobs."""

    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TraceStatus(StrEnum):
    """Outcome status recorded for an agent execution trace step."""

    SUCCESS = "success"
    REJECTED = "rejected"
    ERROR = "error"
