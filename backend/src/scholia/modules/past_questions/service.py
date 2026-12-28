"""Domain service for past-exam question curation with immediate Qdrant synchronization (RF-07)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.embeddings.protocol import EmbeddingService, UsageContext
from scholia.ai.embeddings.reindex import (
    build_past_question_vector_point,
    format_past_question_text,
)
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.retrieval.protocol import VectorStore
from scholia.core.errors import ResourceNotFoundError
from scholia.core.schemas import PaginatedResponse
from scholia.modules.documents.repository import DocumentRepository
from scholia.modules.exams.repository import ExamRepository
from scholia.modules.past_questions.repository import PastQuestionRepository
from scholia.modules.past_questions.schemas import PastQuestionRead, PastQuestionUpdate


class PastQuestionService:
    """Application service coordinating owner-scoped past-question curation and Qdrant sync."""

    def __init__(
        self,
        *,
        past_question_repository: PastQuestionRepository | None = None,
        exam_repository: ExamRepository | None = None,
        document_repository: DocumentRepository | None = None,
        vector_store: VectorStore | None = None,
        embedding_service: EmbeddingService | None = None,
        sparse_encoder: SparseBM25Encoder | None = None,
    ) -> None:
        """Initialize the past-question curation service.

        Args:
            past_question_repository (PastQuestionRepository | None, optional): Repository
                override for tests. Defaults to a fresh ``PastQuestionRepository``.
            exam_repository (ExamRepository | None, optional): Exam repository verifying
                ``owner_id`` ownership. Defaults to ``ExamRepository()``.
            document_repository (DocumentRepository | None, optional): Document repository used
                for validating syllabus topic membership inside ``exam_id``.
            vector_store (VectorStore | None, optional): Abstract ``VectorStore`` boundary for
                immediate Qdrant payload updates, re-upserts, and deletions post-commit.
            embedding_service (EmbeddingService | None, optional): Optional dense embedder used
                to re-vectorize a question when ``stem`` or ``options`` are edited.
            sparse_encoder (SparseBM25Encoder | None, optional): Deterministic BM25 encoder.
                Defaults to ``SparseBM25Encoder()``.
        """
        self._pq_repo = (
            past_question_repository
            if past_question_repository is not None
            else PastQuestionRepository()
        )
        self._exam_repo = exam_repository if exam_repository is not None else ExamRepository()
        self._doc_repo = (
            document_repository if document_repository is not None else DocumentRepository()
        )
        self._vector_store = vector_store
        self._embedding_service = embedding_service
        self._sparse_encoder = sparse_encoder if sparse_encoder is not None else SparseBM25Encoder()

    async def _require_owned_exam(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> None:
        """Verify that ``exam_id`` exists and belongs to ``owner_id``."""
        exam = await self._exam_repo.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

    async def list_questions(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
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
    ) -> PaginatedResponse[PastQuestionRead]:
        """Return a paginated list of owner-scoped past questions matching curation filters.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID | None, optional): Filter by source document UUID.
            topic_id (UUID | None, optional): Filter by linked syllabus topic UUID.
            board (str | None, optional): Filter by examination board.
            exam_year (int | None, optional): Filter by exam year.
            is_active (bool | None, optional): Filter by active status.
            has_visual_dependency (bool | None, optional): Filter by visual dependency flag.
            q (str | None, optional): Substring search query over stem/number.
            page (int, optional): 1-based page number. Defaults to ``1``.
            page_size (int, optional): Items per page. Defaults to ``20``.

        Returns:
            PaginatedResponse[PastQuestionRead]: Paginated curated past questions.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        questions, topics_by_q, total = await self._pq_repo.list_questions(
            session,
            exam_id=exam_id,
            document_id=document_id,
            topic_id=topic_id,
            board=board,
            exam_year=exam_year,
            is_active=is_active,
            has_visual_dependency=has_visual_dependency,
            q=q,
            page=page,
            page_size=page_size,
        )
        items = [
            PastQuestionRead.from_orm_question(item, topics_by_q.get(item.id, []))
            for item in questions
        ]
        return PaginatedResponse.create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_question(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        question_id: UUID,
    ) -> PastQuestionRead:
        """Fetch full details of a single extracted past-exam question.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            question_id (UUID): Target past question UUID.

        Returns:
            PastQuestionRead: Complete past question metadata and derived figure keys.

        Raises:
            ResourceNotFoundError: If the exam or question is not found for ``owner_id``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        loaded = await self._pq_repo.get_question(
            session,
            exam_id=exam_id,
            question_id=question_id,
        )
        if loaded is None:
            raise ResourceNotFoundError(
                f"Past question '{question_id}' was not found in exam '{exam_id}'."
            )
        question, topic_ids = loaded
        return PastQuestionRead.from_orm_question(question, topic_ids)

    async def update_question(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        question_id: UUID,
        data: PastQuestionUpdate,
    ) -> PastQuestionRead:
        """Apply partial curation edits to a past question and synchronize Qdrant immediately.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            question_id (UUID): Target past question UUID.
            data (PastQuestionUpdate): Partial curation update payload.

        Returns:
            PastQuestionRead: Updated past question record after commit and vector sync.

        Raises:
            ResourceNotFoundError: If the exam, question, or any listed topic is not found.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        loaded = await self._pq_repo.get_question(
            session,
            exam_id=exam_id,
            question_id=question_id,
        )
        if loaded is None:
            raise ResourceNotFoundError(
                f"Past question '{question_id}' was not found in exam '{exam_id}'."
            )
        question, existing_topic_ids = loaded

        if "topic_ids" in data.model_fields_set and data.topic_ids is not None:
            missing = await self._doc_repo.find_missing_topic_ids(
                session,
                exam_id=exam_id,
                topic_ids=data.topic_ids,
            )
            if missing:
                raise ResourceNotFoundError(
                    f"One or more syllabus topics were not found in exam '{exam_id}'.",
                    meta={"missing_topic_ids": [str(tid) for tid in missing]},
                )

        updated, effective_topic_ids = await self._pq_repo.update_question(
            session,
            question=question,
            data=data,
            existing_topic_ids=existing_topic_ids,
        )
        await session.commit()

        if self._vector_store is not None:
            text_changed = bool({"stem", "options"} & data.model_fields_set)
            if text_changed and self._embedding_service is not None:
                formatted_text = format_past_question_text(
                    stem=updated.stem,
                    options_json=updated.options_json,
                )
                dense_vec = await self._embedding_service.embed_query(
                    formatted_text,
                    context=UsageContext(
                        owner_id=owner_id,
                        exam_id=exam_id,
                        job_id=None,
                        agent_role="embedding",
                    ),
                )
                point = build_past_question_vector_point(
                    owner_id=owner_id,
                    question=updated,
                    topic_ids=effective_topic_ids,
                    dense_vector=dense_vec,
                    sparse_encoder=self._sparse_encoder,
                )
                await self._vector_store.upsert_points([point])
            else:
                await self._vector_store.update_payload(
                    [updated.id],
                    {
                        "is_active": updated.is_active,
                        "has_visual_dependency": updated.has_visual_dependency,
                        "has_correct_answer": bool(
                            updated.correct_answer and updated.correct_answer.strip()
                        ),
                        "topic_ids": [str(tid) for tid in effective_topic_ids],
                        "board": updated.board,
                        "exam_year": updated.exam_year,
                    },
                )

        return PastQuestionRead.from_orm_question(updated, effective_topic_ids)

    async def delete_question(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        question_id: UUID,
    ) -> None:
        """Delete a past-exam question from PostgreSQL and purge its Qdrant vector post-commit.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            question_id (UUID): Target past question UUID.

        Raises:
            ResourceNotFoundError: If the exam or question is not found for ``owner_id``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        loaded = await self._pq_repo.get_question(
            session,
            exam_id=exam_id,
            question_id=question_id,
        )
        if loaded is None:
            raise ResourceNotFoundError(
                f"Past question '{question_id}' was not found in exam '{exam_id}'."
            )
        question, _ = loaded
        await self._pq_repo.delete_question(session, question=question)
        await session.commit()

        if self._vector_store is not None:
            await self._vector_store.delete_by_point_ids([question_id])
