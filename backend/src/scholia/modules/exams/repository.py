"""PostgreSQL repository for owner-scoped exam CRUD, aggregated stats, and coverage queries."""

from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.db.base import SimulationStatus, utc_now
from scholia.db.models.document import ChunkTopic, Document, DocumentChunk, PastQuestion
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.models.simulation import Simulation
from scholia.modules.exams.schemas import (
    ExamCoverageSummary,
    ExamCreate,
    ExamSummaryStats,
    ExamUpdate,
)

_TWO_DECIMALS = Decimal("0.01")


def _quantize_pct(value: Decimal) -> Decimal:
    """Round a percentage ``Decimal`` to two decimal places using ``ROUND_HALF_UP``."""
    return value.quantize(_TWO_DECIMALS, rounding=ROUND_HALF_UP)


class ExamRepository:
    """SQLAlchemy repository for ``exams`` enforcing mandatory ``owner_id`` isolation."""

    async def list_exams(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Exam], int]:
        """List owner-scoped exams ordered by most recently created first.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            page (int, optional): 1-based page index. Defaults to ``1``.
            page_size (int, optional): Maximum items per page. Defaults to ``20``.

        Returns:
            tuple[list[Exam], int]: Page slice of ``Exam`` rows and total matching row count.
        """
        total = int(
            await session.scalar(select(func.count(Exam.id)).where(Exam.owner_id == owner_id)) or 0
        )
        offset = (page - 1) * page_size
        stmt = (
            select(Exam)
            .where(Exam.owner_id == owner_id)
            .order_by(Exam.created_at.desc(), Exam.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = list((await session.scalars(stmt)).all())
        return rows, total

    async def get_by_id(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> Exam | None:
        """Fetch a single exam strictly scoped to ``owner_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Target exam UUID.

        Returns:
            Exam | None: Matching ``Exam`` row, or ``None`` if absent or owned by another user.
        """
        stmt = select(Exam).where(Exam.id == exam_id, Exam.owner_id == owner_id)
        return await session.scalar(stmt)

    async def create_exam(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        data: ExamCreate,
    ) -> Exam:
        """Insert and flush a new ``Exam`` row for ``owner_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Tenant owner identifier.
            data (ExamCreate): Validated creation payload.

        Returns:
            Exam: Newly flushed ``Exam`` ORM instance.
        """
        exam = Exam(
            owner_id=owner_id,
            name=data.name,
            description=data.description,
            institution=data.institution,
            board=data.board,
            target_year=data.target_year,
            language=data.language,
            default_question_format=data.default_question_format.value,
            options_count=data.options_count,
            wrong_answer_penalty=data.wrong_answer_penalty,
            allow_blank=data.allow_blank,
        )
        session.add(exam)
        await session.flush()
        return exam

    async def update_exam(
        self,
        session: AsyncSession,
        *,
        exam: Exam,
        data: ExamUpdate,
    ) -> Exam:
        """Apply partial updates from ``data.model_fields_set`` onto ``exam`` and flush.

        Args:
            session (AsyncSession): Active database session.
            exam (Exam): Loaded ``Exam`` ORM entity owned by the requester.
            data (ExamUpdate): Partial update payload.

        Returns:
            Exam: Updated and flushed ``Exam`` ORM instance.
        """
        for field_name in data.model_fields_set:
            value = getattr(data, field_name)
            if field_name == "default_question_format" and value is not None:
                value = value.value
            setattr(exam, field_name, value)

        exam.updated_at = utc_now()
        await session.flush()
        return exam

    async def delete_exam(
        self,
        session: AsyncSession,
        *,
        exam: Exam,
    ) -> None:
        """Delete an exam row, cascading relational dependents via PostgreSQL foreign keys.

        Args:
            session (AsyncSession): Active database session.
            exam (Exam): Loaded ``Exam`` ORM entity to delete.
        """
        # NOTE: Orphan blob GC and Qdrant vector purge hooks are wired in PR-06 and PR-08.
        await session.delete(exam)
        await session.flush()

    async def get_summary_stats_by_exam_ids(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_ids: list[UUID],
    ) -> dict[UUID, ExamSummaryStats]:
        """Compute topic, document, completed simulation counts, and mean accuracy in batch.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_ids (list[UUID]): Exam identifiers to aggregate.

        Returns:
            dict[UUID, ExamSummaryStats]: Mapping from exam UUID to summary metrics.
        """
        if not exam_ids:
            return {}

        topic_rows = (
            await session.execute(
                select(SyllabusTopic.exam_id, func.count(SyllabusTopic.id))
                .where(SyllabusTopic.exam_id.in_(exam_ids))
                .group_by(SyllabusTopic.exam_id)
            )
        ).all()
        topic_counts: dict[UUID, int] = {row[0]: int(row[1]) for row in topic_rows}

        doc_rows = (
            await session.execute(
                select(Document.exam_id, func.count(Document.id))
                .where(Document.owner_id == owner_id, Document.exam_id.in_(exam_ids))
                .group_by(Document.exam_id)
            )
        ).all()
        doc_counts: dict[UUID, int] = {row[0]: int(row[1]) for row in doc_rows}

        sim_rows = (
            await session.execute(
                select(
                    Simulation.exam_id,
                    func.count(Simulation.id),
                    func.avg(Simulation.percentage),
                )
                .where(
                    Simulation.owner_id == owner_id,
                    Simulation.exam_id.in_(exam_ids),
                    Simulation.status == SimulationStatus.COMPLETED.value,
                )
                .group_by(Simulation.exam_id)
            )
        ).all()
        sim_stats: dict[UUID, tuple[int, Decimal | None]] = {}
        for row in sim_rows:
            avg_val = row[2]
            avg_pct = _quantize_pct(Decimal(str(avg_val))) if avg_val is not None else None
            sim_stats[row[0]] = (int(row[1]), avg_pct)

        results: dict[UUID, ExamSummaryStats] = {}
        for exam_id in exam_ids:
            completed_count, avg_pct = sim_stats.get(exam_id, (0, None))
            results[exam_id] = ExamSummaryStats(
                topic_count=topic_counts.get(exam_id, 0),
                document_count=doc_counts.get(exam_id, 0),
                completed_simulation_count=completed_count,
                average_accuracy_pct=avg_pct,
            )
        return results

    async def get_coverage_summary(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
    ) -> ExamCoverageSummary:
        """Compute hierarchical syllabus bibliography coverage metrics for a single exam.

        A syllabus node is considered covered if it or any of its descendants links to at least
        one active ``DocumentChunk`` row, matching ``SyllabusTopicNode.total_chunk_count > 0``.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Target exam UUID.

        Returns:
            ExamCoverageSummary: Topic coverage counts, ratio, and active chunk/question totals.
        """
        topic_rows = (
            await session.execute(
                select(SyllabusTopic.id, SyllabusTopic.parent_id).where(
                    SyllabusTopic.exam_id == exam_id
                )
            )
        ).all()
        total_topics = len(topic_rows)

        active_chunk_count = int(
            await session.scalar(
                select(func.count(DocumentChunk.id)).where(
                    DocumentChunk.exam_id == exam_id,
                    DocumentChunk.is_active.is_(True),
                )
            )
            or 0
        )
        active_past_question_count = int(
            await session.scalar(
                select(func.count(PastQuestion.id)).where(
                    PastQuestion.exam_id == exam_id,
                    PastQuestion.is_active.is_(True),
                )
            )
            or 0
        )

        if total_topics == 0:
            return ExamCoverageSummary(
                total_topics=0,
                covered_topics=0,
                uncovered_topics=0,
                active_chunk_count=active_chunk_count,
                active_past_question_count=active_past_question_count,
                coverage_ratio_pct=Decimal("0.00"),
            )

        directly_covered_rows = (
            await session.execute(
                select(ChunkTopic.topic_id)
                .join(DocumentChunk, ChunkTopic.chunk_id == DocumentChunk.id)
                .where(
                    DocumentChunk.exam_id == exam_id,
                    DocumentChunk.is_active.is_(True),
                )
                .distinct()
            )
        ).all()
        covered_set: set[UUID] = {row[0] for row in directly_covered_rows}

        parent_by_id: dict[UUID, UUID | None] = {row[0]: row[1] for row in topic_rows}
        children_by_parent: dict[UUID, list[UUID]] = defaultdict(list)
        for topic_id, parent_id in parent_by_id.items():
            if parent_id is not None and parent_id in parent_by_id:
                children_by_parent[parent_id].append(topic_id)

        # Propagate coverage upward from every directly covered node to its ancestors.
        for topic_id in list(covered_set):
            current = parent_by_id.get(topic_id)
            visited: set[UUID] = {topic_id}
            while current is not None and current in parent_by_id and current not in visited:
                visited.add(current)
                covered_set.add(current)
                current = parent_by_id.get(current)

        covered_topics = len(covered_set & parent_by_id.keys())
        uncovered_topics = total_topics - covered_topics
        ratio = _quantize_pct((Decimal(covered_topics) / Decimal(total_topics)) * Decimal("100"))

        return ExamCoverageSummary(
            total_topics=total_topics,
            covered_topics=covered_topics,
            uncovered_topics=uncovered_topics,
            active_chunk_count=active_chunk_count,
            active_past_question_count=active_past_question_count,
            coverage_ratio_pct=ratio,
        )
