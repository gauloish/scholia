"""Domain service orchestrating owner-scoped exam lifecycle, metrics, and coverage summaries."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.retrieval.protocol import VectorStore
from scholia.core.errors import ResourceNotFoundError
from scholia.core.schemas import PaginatedResponse
from scholia.core.storage.protocol import StorageService
from scholia.modules.documents.repository import DocumentRepository, collect_orphan_stored_files
from scholia.modules.exams.repository import ExamRepository
from scholia.modules.exams.schemas import (
    ExamCreate,
    ExamDetail,
    ExamListItem,
    ExamRead,
    ExamSummaryStats,
    ExamUpdate,
)


class ExamService:
    """Application service coordinating exam CRUD, owner isolation, and summary projections."""

    def __init__(
        self,
        repository: ExamRepository | None = None,
        *,
        document_repository: DocumentRepository | None = None,
        storage: StorageService | None = None,
        vector_store: VectorStore | None = None,
    ) -> None:
        """Initialize the exam service.

        Args:
            repository (ExamRepository | None, optional): Repository override for unit tests.
                Defaults to a fresh ``ExamRepository``.
            document_repository (DocumentRepository | None, optional): Optional document
                repository used to collect blob references for safe GC upon exam deletion.
            storage (StorageService | None, optional): Optional object storage boundary used to
                remove orphaned physical blobs and derived directories post-commit.
            vector_store (VectorStore | None, optional): Optional vector store boundary used to
                purge all exam points post-commit.
        """
        self._repository = repository if repository is not None else ExamRepository()
        self._document_repository = document_repository
        self._storage = storage
        self._vector_store = vector_store

    async def list_exams(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[ExamListItem]:
        """Return a paginated list of owner-scoped exams enriched with summary counters.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            page (int, optional): 1-based page index. Defaults to ``1``.
            page_size (int, optional): Page size limit (``1..100``). Defaults to ``20``.

        Returns:
            PaginatedResponse[ExamListItem]: Paginated exam cards with summary statistics.
        """
        exams, total = await self._repository.list_exams(
            session,
            owner_id=owner_id,
            page=page,
            page_size=page_size,
        )
        stats_map = await self._repository.get_summary_stats_by_exam_ids(
            session,
            owner_id=owner_id,
            exam_ids=[exam.id for exam in exams],
        )
        items = [
            ExamListItem(
                **ExamRead.model_validate(exam).model_dump(),
                stats=stats_map.get(exam.id, ExamSummaryStats()),
            )
            for exam in exams
        ]
        return PaginatedResponse.create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    async def create_exam(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        data: ExamCreate,
    ) -> ExamRead:
        """Create and persist a new exam owned by ``owner_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            data (ExamCreate): Validated creation payload.

        Returns:
            ExamRead: Persisted exam representation.
        """
        exam = await self._repository.create_exam(session, owner_id=owner_id, data=data)
        await session.commit()
        return ExamRead.model_validate(exam)

    async def get_exam(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> ExamDetail:
        """Fetch full exam details, summary stats, and syllabus coverage for ``exam_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Target exam UUID.

        Returns:
            ExamDetail: Complete exam metadata enriched with summary and coverage metrics.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        exam = await self._repository.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

        stats_map = await self._repository.get_summary_stats_by_exam_ids(
            session,
            owner_id=owner_id,
            exam_ids=[exam.id],
        )
        coverage = await self._repository.get_coverage_summary(session, exam_id=exam.id)
        return ExamDetail(
            **ExamRead.model_validate(exam).model_dump(),
            stats=stats_map.get(exam.id, ExamSummaryStats()),
            coverage=coverage,
        )

    async def update_exam(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        data: ExamUpdate,
    ) -> ExamRead:
        """Partially update exam metadata or default scoring rules.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Target exam UUID.
            data (ExamUpdate): Partial update payload.

        Returns:
            ExamRead: Updated exam representation after commit.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        exam = await self._repository.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

        updated = await self._repository.update_exam(session, exam=exam, data=data)
        await session.commit()
        return ExamRead.model_validate(updated)

    async def delete_exam(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> None:
        """Delete an exam and all relational dependents strictly scoped to ``owner_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Target exam UUID.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        exam = await self._repository.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

        doc_ids: list[UUID] = []
        candidate_file_ids: list[UUID] = []
        if self._document_repository is not None:
            doc_ids, candidate_file_ids = await self._document_repository.list_exam_blob_references(
                session,
                exam_id=exam.id,
            )

        await self._repository.delete_exam(session, exam=exam)
        orphan_storage_keys = (
            await collect_orphan_stored_files(session, candidate_file_ids)
            if candidate_file_ids
            else []
        )
        await session.commit()

        if self._vector_store is not None:
            await self._vector_store.delete_by_exam(owner_id, exam.id)

        if self._storage is not None:
            for storage_key in orphan_storage_keys:
                await self._storage.delete(storage_key)
            for doc_id in doc_ids:
                await self._storage.delete_derived_dir(doc_id)
