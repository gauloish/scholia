"""PostgreSQL repository for past-exam question filtering, curation updates, and deletion."""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.db.base import utc_now
from scholia.db.models.document import PastQuestion, PastQuestionTopic
from scholia.modules.past_questions.schemas import PastQuestionUpdate


class PastQuestionRepository:
    """SQLAlchemy repository for ``past_questions`` and ``past_question_topics``."""

    async def list_questions(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        document_id: UUID | None = None,
        topic_id: UUID | None = None,
        board: str | None = None,
        exam_year: int | None = None,
        is_active: bool | None = None,
        has_visual_dependency: bool | None = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[PastQuestion], dict[UUID, list[UUID]], int]:
        """List paginated past-exam questions for ``exam_id`` with multi-criteria curation filters.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID (ownership verified by caller).
            document_id (UUID | None, optional): Filter by source document UUID.
            topic_id (UUID | None, optional): Filter by linked syllabus topic UUID.
            board (str | None, optional): Case-insensitive examination board filter.
            exam_year (int | None, optional): Exact exam year filter.
            is_active (bool | None, optional): Active curation status filter.
            has_visual_dependency (bool | None, optional): Visual dependency flag filter.
            q (str | None, optional): Case-insensitive substring search across stem/number.
            page (int, optional): 1-based page number. Defaults to ``1``.
            page_size (int, optional): Page size limit. Defaults to ``20``.

        Returns:
            tuple[list[PastQuestion], dict[UUID, list[UUID]], int]: Page of questions,
                mapping from ``question.id`` to linked topic UUIDs, and total matching count.
        """
        conditions: list[Any] = [PastQuestion.exam_id == exam_id]
        if document_id is not None:
            conditions.append(PastQuestion.document_id == document_id)
        if board is not None and board.strip():
            conditions.append(func.lower(PastQuestion.board) == board.strip().lower())
        if exam_year is not None:
            conditions.append(PastQuestion.exam_year == exam_year)
        if is_active is not None:
            conditions.append(PastQuestion.is_active.is_(is_active))
        if has_visual_dependency is not None:
            conditions.append(PastQuestion.has_visual_dependency.is_(has_visual_dependency))
        if q is not None and q.strip():
            pattern = f"%{q.strip()}%"
            conditions.append(
                or_(
                    PastQuestion.stem.ilike(pattern),
                    PastQuestion.question_number.ilike(pattern),
                )
            )
        if topic_id is not None:
            topic_subquery = select(PastQuestionTopic.past_question_id).where(
                PastQuestionTopic.topic_id == topic_id
            )
            conditions.append(PastQuestion.id.in_(topic_subquery))

        total = int(
            await session.scalar(select(func.count(PastQuestion.id)).where(*conditions)) or 0
        )
        offset = (page - 1) * page_size
        questions = list(
            (
                await session.scalars(
                    select(PastQuestion)
                    .where(*conditions)
                    .order_by(
                        PastQuestion.exam_year.desc().nullslast(),
                        PastQuestion.page_number.asc().nullslast(),
                        PastQuestion.created_at.asc(),
                        PastQuestion.id.asc(),
                    )
                    .offset(offset)
                    .limit(page_size)
                )
            ).all()
        )
        if not questions:
            return [], {}, total

        q_ids = [item.id for item in questions]
        topic_rows = (
            await session.execute(
                select(
                    PastQuestionTopic.past_question_id,
                    PastQuestionTopic.topic_id,
                ).where(PastQuestionTopic.past_question_id.in_(q_ids))
            )
        ).all()
        topics_by_q: dict[UUID, list[UUID]] = defaultdict(list)
        for pq_id, tid in topic_rows:
            topics_by_q[pq_id].append(tid)

        return questions, dict(topics_by_q), total

    async def get_question(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        question_id: UUID,
    ) -> tuple[PastQuestion, list[UUID]] | None:
        """Fetch a single past-exam question and its linked syllabus topic UUIDs.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            question_id (UUID): Target past question UUID.

        Returns:
            tuple[PastQuestion, list[UUID]] | None: Loaded question and topic IDs, or ``None``.
        """
        question = await session.scalar(
            select(PastQuestion).where(
                PastQuestion.id == question_id,
                PastQuestion.exam_id == exam_id,
            )
        )
        if question is None:
            return None

        topic_ids = list(
            (
                await session.scalars(
                    select(PastQuestionTopic.topic_id).where(
                        PastQuestionTopic.past_question_id == question.id
                    )
                )
            ).all()
        )
        return question, topic_ids

    async def update_question(
        self,
        session: AsyncSession,
        *,
        question: PastQuestion,
        data: PastQuestionUpdate,
        existing_topic_ids: list[UUID],
    ) -> tuple[PastQuestion, list[UUID]]:
        """Apply partial curation updates and optional topic link replacement onto ``question``.

        Args:
            session (AsyncSession): Active database session.
            question (PastQuestion): Loaded ORM instance.
            data (PastQuestionUpdate): Partial curation payload.
            existing_topic_ids (list[UUID]): Previously linked syllabus topic UUIDs.

        Returns:
            tuple[PastQuestion, list[UUID]]: Updated ORM instance and effective linked topic IDs.
        """
        if "stem" in data.model_fields_set and data.stem is not None:
            question.stem = data.stem.strip()
        if "options" in data.model_fields_set and data.options is not None:
            question.options_json = [opt.model_dump() for opt in data.options]
        if "correct_answer" in data.model_fields_set:
            question.correct_answer = data.correct_answer
        if "has_visual_dependency" in data.model_fields_set and (
            data.has_visual_dependency is not None
        ):
            question.has_visual_dependency = data.has_visual_dependency
        if "is_active" in data.model_fields_set and data.is_active is not None:
            question.is_active = data.is_active
        if "board" in data.model_fields_set:
            question.board = data.board.strip() if data.board and data.board.strip() else None
        if "exam_year" in data.model_fields_set:
            question.exam_year = data.exam_year

        effective_topic_ids = list(existing_topic_ids)
        if "topic_ids" in data.model_fields_set and data.topic_ids is not None:
            deduped = list(dict.fromkeys(data.topic_ids))
            await session.execute(
                delete(PastQuestionTopic).where(PastQuestionTopic.past_question_id == question.id)
            )
            await session.flush()
            for tid in deduped:
                session.add(
                    PastQuestionTopic(
                        past_question_id=question.id,
                        topic_id=tid,
                        source="manual",
                    )
                )
            effective_topic_ids = deduped

        question.updated_at = utc_now()
        await session.flush()
        return question, effective_topic_ids

    async def delete_question(
        self,
        session: AsyncSession,
        *,
        question: PastQuestion,
    ) -> None:
        """Delete a past-exam question row from PostgreSQL.

        Args:
            session (AsyncSession): Active database session.
            question (PastQuestion): Loaded ORM instance to delete.
        """
        await session.delete(question)
        await session.flush()
