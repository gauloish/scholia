"""Domain service orchestrating document upload, 2-level deduplication, jobs, and safe blob GC.

Implements the document lifecycle and storage invariants specified in
``docs/specs/03-data-storage-and-async.md`` (Section 4.2) and
``docs/specs/04-api-and-frontend-contract.md`` (Section 2.4).
"""

from __future__ import annotations

import hashlib
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.embeddings.guard import EmbeddingConfigGuard
from scholia.ai.retrieval.protocol import VectorStore
from scholia.core.config import Settings
from scholia.core.errors import DuplicateDocumentError, ResourceNotFoundError
from scholia.core.schemas import PaginatedResponse
from scholia.core.storage.protocol import StorageService
from scholia.db.base import DocType, DocumentStatus, JobType
from scholia.modules.documents.repository import DocumentRepository
from scholia.modules.documents.schemas import (
    DocumentChunkRead,
    DocumentDetail,
    DocumentRead,
    DocumentUpdate,
    DocumentUploadResponse,
)
from scholia.modules.documents.validation import (
    ValidatedUpload,
    validate_page_range,
)
from scholia.modules.exams.repository import ExamRepository
from scholia.modules.jobs.repository import JobRepository
from scholia.modules.jobs.schemas import JobRead

DOC_TYPE_TO_JOB_TYPE: dict[DocType, JobType] = {
    DocType.SYLLABUS: JobType.INGEST_SYLLABUS,
    DocType.BIBLIOGRAPHY: JobType.INGEST_BIBLIOGRAPHY,
    DocType.PAST_EXAM: JobType.INGEST_PAST_EXAM,
}


def _clean_optional_text(value: str | None) -> str | None:
    """Trim optional text form fields and collapse whitespace-only values to ``None``."""
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed if trimmed else None


class DocumentService:
    """Application service managing exam documents, 2-level deduplication, jobs, and blob GC."""

    def __init__(
        self,
        *,
        storage: StorageService,
        document_repository: DocumentRepository | None = None,
        exam_repository: ExamRepository | None = None,
        job_repository: JobRepository | None = None,
        vector_store: VectorStore | None = None,
        embedding_guard: EmbeddingConfigGuard | None = None,
        settings: Settings | None = None,
    ) -> None:
        """Initialize the document service with storage and domain repositories.

        Args:
            storage (StorageService): Abstract CAS object storage boundary.
            document_repository (DocumentRepository | None, optional): Document repository
                override for tests. Defaults to a fresh ``DocumentRepository``.
            exam_repository (ExamRepository | None, optional): Exam repository used to enforce
                ``owner_id`` isolation. Defaults to a fresh ``ExamRepository``.
            job_repository (JobRepository | None, optional): Job repository used to enqueue
                ``ingest_*`` jobs transactionally. Defaults to a fresh ``JobRepository``.
            vector_store (VectorStore | None, optional): Optional vector store boundary for
                payload sync and post-commit vector purges.
            embedding_guard (EmbeddingConfigGuard | None, optional): Optional compatibility guard
                blocking ingestion when ``.env`` diverges from ``system_embedding_config``.
            settings (Settings | None, optional): Runtime settings paired with ``embedding_guard``.
        """
        self._storage = storage
        self._doc_repo = (
            document_repository if document_repository is not None else DocumentRepository()
        )
        self._exam_repo = exam_repository if exam_repository is not None else ExamRepository()
        self._job_repo = job_repository if job_repository is not None else JobRepository()
        self._vector_store = vector_store
        self._embedding_guard = embedding_guard
        self._settings = settings

    async def _check_embedding_config(self, session: AsyncSession) -> None:
        """Block new ingestion jobs with ``503`` if embedding config diverges from DB state."""
        if self._embedding_guard is not None and self._settings is not None:
            await self._embedding_guard.assert_aligned(session, self._settings)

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

    async def _validate_exam_topics(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        topic_ids: list[UUID],
    ) -> None:
        """Verify that every referenced syllabus topic belongs to ``exam_id``."""
        missing = await self._doc_repo.find_missing_topic_ids(
            session,
            exam_id=exam_id,
            topic_ids=topic_ids,
        )
        if missing:
            raise ResourceNotFoundError(
                f"One or more syllabus topics were not found in exam '{exam_id}'.",
                meta={"missing_topic_ids": [str(tid) for tid in missing]},
            )

    async def list_documents(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        doc_type: DocType | None = None,
        status: DocumentStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[DocumentRead]:
        """Return a paginated list of documents attached to an owner-scoped exam.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            doc_type (DocType | None, optional): Filter by document type.
            status (DocumentStatus | None, optional): Filter by ingestion status.
            page (int, optional): 1-based page number. Defaults to ``1``.
            page_size (int, optional): Items per page. Defaults to ``20``.

        Returns:
            PaginatedResponse[DocumentRead]: Paginated list of document summaries.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        pairs, total = await self._doc_repo.list_documents(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            doc_type=doc_type,
            status=status,
            page=page,
            page_size=page_size,
        )
        items = [DocumentRead.from_orm_pair(doc, blob) for doc, blob in pairs]
        return PaginatedResponse.create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    async def upload_document(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        primary_file: ValidatedUpload,
        doc_type: DocType,
        work_title: str | None = None,
        author: str | None = None,
        board: str | None = None,
        exam_year: int | None = None,
        page_range_start: int | None = None,
        page_range_end: int | None = None,
        topic_ids: list[UUID] | None = None,
        answer_key_file: ValidatedUpload | None = None,
        answer_key_text: str | None = None,
        allow_vlm_fallback: bool = True,
        default_max_attempts: int = 3,
    ) -> DocumentUploadResponse:
        """Persist a validated document with 2-level SHA-256 dedup and enqueue its ingest job.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Target exam UUID.
            primary_file (ValidatedUpload): Size- and signature-validated primary document bytes.
            doc_type (DocType): Logical document type selecting the ingestion pipeline.
            work_title (str | None, optional): Optional work title for scholia citations.
            author (str | None, optional): Optional author name.
            board (str | None, optional): Optional examination board.
            exam_year (int | None, optional): Optional exam year.
            page_range_start (int | None, optional): Optional 1-based start page filter.
            page_range_end (int | None, optional): Optional 1-based end page filter.
            topic_ids (list[UUID] | None, optional): Pre-linked syllabus topic UUIDs.
            answer_key_file (ValidatedUpload | None, optional): Optional answer-key file upload.
            answer_key_text (str | None, optional): Optional raw answer-key text.
            allow_vlm_fallback (bool, optional): Whether VLM fallback is permitted on triage.
                Defaults to ``True``.
            default_max_attempts (int, optional): Job retry ceiling. Defaults to ``3``.

        Returns:
            DocumentUploadResponse: Created ``DocumentRead`` and enqueued ``JobRead``.

        Raises:
            ResourceNotFoundError: If ``exam_id`` or any listed ``topic_ids`` are missing.
            InvalidPageRangeError: If ``page_range_start`` / ``page_range_end`` are invalid.
            DuplicateDocumentError: If the same SHA-256 already exists in ``exam_id`` (``409``).
        """
        await self._check_embedding_config(session)
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        validated_start, validated_end = validate_page_range(page_range_start, page_range_end)

        resolved_topic_ids = list(topic_ids or [])
        await self._validate_exam_topics(session, exam_id=exam_id, topic_ids=resolved_topic_ids)

        # Level-2 deduplication check prior to writing physical blobs to CAS storage.
        primary_sha256 = hashlib.sha256(primary_file.data).hexdigest()
        existing = await self._doc_repo.get_by_exam_and_sha256(
            session,
            exam_id=exam_id,
            sha256=primary_sha256,
        )
        if existing is not None:
            raise DuplicateDocumentError(
                f"A document with identical content already exists in exam '{exam_id}'.",
                meta={"existing_document_id": str(existing.id)},
            )

        # Level-1 physical CAS deduplication via StorageService.
        stored_primary = await self._storage.put_blob(primary_file.data, primary_file.mime_type)
        stored_answer_key = (
            await self._storage.put_blob(answer_key_file.data, answer_key_file.mime_type)
            if answer_key_file is not None
            else None
        )

        try:
            primary_row = await self._doc_repo.get_or_create_stored_file(
                session,
                sha256=stored_primary.sha256,
                storage_key=stored_primary.storage_key,
                mime_type=primary_file.mime_type,
                size_bytes=stored_primary.size_bytes,
            )
            answer_key_row = (
                await self._doc_repo.get_or_create_stored_file(
                    session,
                    sha256=stored_answer_key.sha256,
                    storage_key=stored_answer_key.storage_key,
                    mime_type=answer_key_file.mime_type,
                    size_bytes=stored_answer_key.size_bytes,
                )
                if stored_answer_key is not None and answer_key_file is not None
                else None
            )

            document = await self._doc_repo.create_document(
                session,
                owner_id=owner_id,
                exam_id=exam_id,
                stored_file_id=primary_row.id,
                doc_type=doc_type,
                sha256=stored_primary.sha256,
                original_filename=primary_file.filename,
                work_title=_clean_optional_text(work_title),
                author=_clean_optional_text(author),
                board=_clean_optional_text(board),
                exam_year=exam_year,
                page_range_start=validated_start,
                page_range_end=validated_end,
                default_topic_ids=resolved_topic_ids,
                answer_key_file_id=answer_key_row.id if answer_key_row is not None else None,
                answer_key_raw_text=_clean_optional_text(answer_key_text),
            )
            job = await self._job_repo.create_job(
                session,
                owner_id=owner_id,
                exam_id=exam_id,
                job_type=DOC_TYPE_TO_JOB_TYPE[doc_type],
                payload_json={
                    "document_id": str(document.id),
                    "allow_vlm_fallback": allow_vlm_fallback,
                },
                max_attempts=default_max_attempts,
                stage_code="queued",
                stage_message=(
                    f"Documento '{document.original_filename}' enfileirado para ingestão."
                ),
            )
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            duplicate = await self._doc_repo.get_by_exam_and_sha256(
                session,
                exam_id=exam_id,
                sha256=primary_sha256,
            )
            if duplicate is not None:
                raise DuplicateDocumentError(
                    f"A document with identical content already exists in exam '{exam_id}'.",
                    meta={"existing_document_id": str(duplicate.id)},
                ) from exc
            raise

        return DocumentUploadResponse(
            document=DocumentRead.from_orm_pair(document, primary_row),
            job=JobRead.model_validate(job),
        )

    async def get_document(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        document_id: UUID,
    ) -> DocumentDetail:
        """Fetch full document details including extracted chunk and past-question counts.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID): Target document UUID.

        Returns:
            DocumentDetail: Document metadata enriched with extraction counters.

        Raises:
            ResourceNotFoundError: If the exam or document does not exist for ``owner_id``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        pair = await self._doc_repo.get_document(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            document_id=document_id,
        )
        if pair is None:
            raise ResourceNotFoundError(
                f"Document '{document_id}' was not found in exam '{exam_id}'."
            )
        document, stored_file = pair
        chunk_count, pq_count = await self._doc_repo.get_document_counts(
            session,
            document_id=document.id,
        )
        base = DocumentRead.from_orm_pair(document, stored_file)
        return DocumentDetail(
            **base.model_dump(),
            chunk_count=chunk_count,
            past_question_count=pq_count,
        )

    async def list_chunks(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        document_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[DocumentChunkRead]:
        """Return paginated bibliographic chunks persisted for ``document_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID): Target document UUID.
            page (int, optional): 1-based page number. Defaults to ``1``.
            page_size (int, optional): Items per page. Defaults to ``20``.

        Returns:
            PaginatedResponse[DocumentChunkRead]: Paginated chunks with scholia metadata.

        Raises:
            ResourceNotFoundError: If the exam or document does not exist for ``owner_id``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        pair = await self._doc_repo.get_document(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            document_id=document_id,
        )
        if pair is None:
            raise ResourceNotFoundError(
                f"Document '{document_id}' was not found in exam '{exam_id}'."
            )

        chunks, topics_by_chunk, total = await self._doc_repo.list_chunks(
            session,
            exam_id=exam_id,
            document_id=document_id,
            page=page,
            page_size=page_size,
        )
        items = [
            DocumentChunkRead.from_orm_chunk(chunk, topics_by_chunk.get(chunk.id, []))
            for chunk in chunks
        ]
        return PaginatedResponse.create(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
        )

    async def update_document(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        document_id: UUID,
        data: DocumentUpdate,
    ) -> DocumentRead:
        """Partially update document bibliographic metadata or default syllabus topic links.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID): Target document UUID.
            data (DocumentUpdate): Partial metadata update payload.

        Returns:
            DocumentRead: Updated document summary after commit.

        Raises:
            ResourceNotFoundError: If the exam, document, or any listed topic does not exist.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        pair = await self._doc_repo.get_document(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            document_id=document_id,
        )
        if pair is None:
            raise ResourceNotFoundError(
                f"Document '{document_id}' was not found in exam '{exam_id}'."
            )
        document, stored_file = pair

        if "default_topic_ids" in data.model_fields_set and data.default_topic_ids is not None:
            await self._validate_exam_topics(
                session,
                exam_id=exam_id,
                topic_ids=data.default_topic_ids,
            )

        updated = await self._doc_repo.update_document(session, document=document, data=data)
        chunk_ids: list[UUID] = []
        pq_ids: list[UUID] = []
        if self._vector_store is not None and (
            {"work_title", "board", "exam_year"} & data.model_fields_set
        ):
            chunk_ids, pq_ids = await self._doc_repo.list_document_point_ids(
                session,
                document_id=document.id,
            )
        await session.commit()

        if self._vector_store is not None:
            if "work_title" in data.model_fields_set and chunk_ids:
                await self._vector_store.update_payload(
                    chunk_ids,
                    {"work_title": updated.work_title or updated.original_filename},
                )
            pq_patch: dict[str, object] = {}
            if "board" in data.model_fields_set:
                pq_patch["board"] = updated.board
            if "exam_year" in data.model_fields_set:
                pq_patch["exam_year"] = updated.exam_year
            if pq_patch and pq_ids:
                await self._vector_store.update_payload(pq_ids, pq_patch)

        return DocumentRead.from_orm_pair(updated, stored_file)

    async def reprocess_document(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        document_id: UUID,
        allow_vlm_fallback: bool = True,
        default_max_attempts: int = 3,
    ) -> DocumentUploadResponse:
        """Clear prior extracted artifacts for a document and enqueue a fresh ingestion job.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID): Target document UUID.
            allow_vlm_fallback (bool, optional): Whether VLM fallback is permitted on rerun.
                Defaults to ``True``.
            default_max_attempts (int, optional): Job retry ceiling. Defaults to ``3``.

        Returns:
            DocumentUploadResponse: Reset ``DocumentRead`` and newly enqueued ``JobRead``.

        Raises:
            ResourceNotFoundError: If the exam or document does not exist for ``owner_id``.
        """
        await self._check_embedding_config(session)
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        pair = await self._doc_repo.get_document(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            document_id=document_id,
        )
        if pair is None:
            raise ResourceNotFoundError(
                f"Document '{document_id}' was not found in exam '{exam_id}'."
            )
        document, stored_file = pair

        await self._doc_repo.reset_for_reprocess(session, document=document)
        doc_type = DocType(document.doc_type)
        job = await self._job_repo.create_job(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            job_type=DOC_TYPE_TO_JOB_TYPE[doc_type],
            payload_json={
                "document_id": str(document.id),
                "allow_vlm_fallback": allow_vlm_fallback,
                "reprocess": True,
            },
            max_attempts=default_max_attempts,
            stage_code="queued",
            stage_message=f"Reprocessamento de '{document.original_filename}' enfileirado.",
        )
        await session.commit()

        if self._vector_store is not None:
            await self._vector_store.delete_by_document(owner_id, exam_id, document_id)

        return DocumentUploadResponse(
            document=DocumentRead.from_orm_pair(document, stored_file),
            job=JobRead.model_validate(job),
        )

    async def delete_document(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        document_id: UUID,
    ) -> None:
        """Delete a document and safely garbage-collect unreferenced physical blobs post-commit.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID): Target document UUID.

        Raises:
            ResourceNotFoundError: If the exam or document does not exist for ``owner_id``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        pair = await self._doc_repo.get_document(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            document_id=document_id,
        )
        if pair is None:
            raise ResourceNotFoundError(
                f"Document '{document_id}' was not found in exam '{exam_id}'."
            )
        document, _ = pair

        orphan_storage_keys = await self._doc_repo.delete_document_and_collect_orphans(
            session,
            document=document,
        )
        await session.commit()

        if self._vector_store is not None:
            await self._vector_store.delete_by_document(owner_id, exam_id, document_id)

        # Perform physical CAS cleanup strictly after database commit succeeds.
        for storage_key in orphan_storage_keys:
            await self._storage.delete(storage_key)
        await self._storage.delete_derived_dir(document_id)
