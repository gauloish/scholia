"""PostgreSQL repository for hierarchical syllabus topics and coverage association lookups."""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.db.models.document import (
    ChunkTopic,
    DocumentChunk,
    PastQuestion,
    PastQuestionTopic,
)
from scholia.db.models.exam import SyllabusTopic


class SyllabusRepository:
    """SQLAlchemy repository for ``syllabus_topics`` scoped to a validated parent ``exam_id``."""

    async def list_topics_for_exam(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        for_update: bool = False,
    ) -> list[SyllabusTopic]:
        """Load all syllabus topic rows belonging to ``exam_id`` in canonical tree order.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            for_update (bool, optional): Acquire row-level ``FOR UPDATE`` locks when mutating
                hierarchy structure atomically. Defaults to ``False``.

        Returns:
            list[SyllabusTopic]: Flat list of syllabus topics belonging to ``exam_id``.
        """
        stmt = (
            select(SyllabusTopic)
            .where(SyllabusTopic.exam_id == exam_id)
            .order_by(
                SyllabusTopic.depth.asc(),
                SyllabusTopic.order_index.asc(),
                SyllabusTopic.created_at.asc(),
            )
        )
        if for_update:
            stmt = stmt.with_for_update()
        return list((await session.scalars(stmt)).all())

    async def get_topic(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        topic_id: UUID,
    ) -> SyllabusTopic | None:
        """Fetch a single syllabus topic belonging to ``exam_id``.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            topic_id (UUID): Target topic UUID.

        Returns:
            SyllabusTopic | None: Matching topic row, or ``None`` if absent or in another exam.
        """
        stmt = select(SyllabusTopic).where(
            SyllabusTopic.id == topic_id,
            SyllabusTopic.exam_id == exam_id,
        )
        return await session.scalar(stmt)

    async def next_sibling_order_index(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        parent_id: UUID | None,
    ) -> int:
        """Compute the next available ``order_index`` under ``(exam_id, parent_id)``.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            parent_id (UUID | None): Target parent UUID (``None`` for roots).

        Returns:
            int: ``max(order_index) + 1`` among siblings, or ``0`` if no siblings exist yet.
        """
        parent_filter = (
            SyllabusTopic.parent_id.is_(None)
            if parent_id is None
            else SyllabusTopic.parent_id == parent_id
        )
        max_order: int | None = await session.scalar(
            select(func.max(SyllabusTopic.order_index)).where(
                SyllabusTopic.exam_id == exam_id,
                parent_filter,
            )
        )
        return 0 if max_order is None else int(max_order) + 1

    async def create_topic(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        parent_id: UUID | None,
        code: str | None,
        title: str,
        description: str | None,
        order_index: int,
        depth: int,
    ) -> SyllabusTopic:
        """Insert and flush a new ``SyllabusTopic`` row.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            parent_id (UUID | None): Optional parent topic UUID.
            code (str | None): Optional syllabus code.
            title (str): Topic title.
            description (str | None): Optional description.
            order_index (int): Zero-based sibling position.
            depth (int): Validated nesting depth (``0..6``).

        Returns:
            SyllabusTopic: Newly flushed ORM row.
        """
        topic = SyllabusTopic(
            exam_id=exam_id,
            parent_id=parent_id,
            code=code,
            title=title,
            description=description,
            order_index=order_index,
            depth=depth,
        )
        session.add(topic)
        await session.flush()
        return topic

    async def delete_topic(self, session: AsyncSession, *, topic: SyllabusTopic) -> None:
        """Delete a syllabus topic row, cascading descendants via PostgreSQL FK constraints.

        Args:
            session (AsyncSession): Active database session.
            topic (SyllabusTopic): Loaded ORM instance to delete.
        """
        # NOTE: Qdrant syllabus vector synchronization/purge is wired in PR-08.
        await session.delete(topic)
        await session.flush()

    async def get_direct_coverage_maps(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
    ) -> tuple[dict[UUID, set[UUID]], dict[UUID, set[UUID]]]:
        """Fetch direct active chunk and past-question UUID sets per syllabus topic for an exam.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Target exam UUID.

        Returns:
            tuple[dict[UUID, set[UUID]], dict[UUID, set[UUID]]]: Pair of mappings
                ``(chunk_ids_by_topic, past_question_ids_by_topic)`` containing only active rows.
        """
        chunk_rows = (
            await session.execute(
                select(ChunkTopic.topic_id, ChunkTopic.chunk_id)
                .join(DocumentChunk, ChunkTopic.chunk_id == DocumentChunk.id)
                .where(
                    DocumentChunk.exam_id == exam_id,
                    DocumentChunk.is_active.is_(True),
                )
            )
        ).all()
        chunk_ids_by_topic: dict[UUID, set[UUID]] = defaultdict(set)
        for topic_id, chunk_id in chunk_rows:
            chunk_ids_by_topic[topic_id].add(chunk_id)

        pq_rows = (
            await session.execute(
                select(PastQuestionTopic.topic_id, PastQuestionTopic.past_question_id)
                .join(PastQuestion, PastQuestionTopic.past_question_id == PastQuestion.id)
                .where(
                    PastQuestion.exam_id == exam_id,
                    PastQuestion.is_active.is_(True),
                )
            )
        ).all()
        pq_ids_by_topic: dict[UUID, set[UUID]] = defaultdict(set)
        for topic_id, pq_id in pq_rows:
            pq_ids_by_topic[topic_id].add(pq_id)

        return dict(chunk_ids_by_topic), dict(pq_ids_by_topic)
