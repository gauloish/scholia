"""PostgreSQL repository for documents, 2-level SHA-256 deduplication, chunks, and blob GC.

Implements the persistence and safe garbage-collection invariants specified in
``docs/specs/03-data-storage-and-async.md`` (Sections 3.3, 3.4, and 4.2).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.db.base import DocType, DocumentStatus, utc_now
from scholia.db.models.document import (
    ChunkTopic,
    Document,
    DocumentChunk,
    PastQuestion,
    StoredFile,
)
from scholia.db.models.exam import SyllabusTopic
from scholia.modules.documents.schemas import DocumentUpdate


async def collect_orphan_stored_files(
    session: AsyncSession,
    candidate_file_ids: Iterable[UUID],
) -> list[str]:
    """Delete unreferenced ``stored_files`` rows under row locks and return their storage keys.

    Must be invoked inside the same database transaction after deleting the referencing
    ``Document`` or ``Exam`` rows and calling ``session.flush()``. The caller must only delete
    the returned physical ``storage_key`` entries from ``StorageService`` **after**
    ``session.commit()`` succeeds.

    Args:
        session (AsyncSession): Active transaction session where referencing rows were flushed.
        candidate_file_ids (Iterable[UUID]): ``stored_files.id`` values formerly referenced by
            deleted documents (both primary blobs and optional answer-key blobs).

    Returns:
        list[str]: Physical ``storage_key`` strings whose ``stored_files`` rows were removed and
            should be deleted from ``StorageService`` post-commit.
    """
    ordered_ids = sorted(set(candidate_file_ids), key=str)
    orphan_storage_keys: list[str] = []

    for file_id in ordered_ids:
        stored_file = await session.scalar(
            select(StoredFile).where(StoredFile.id == file_id).with_for_update()
        )
        if stored_file is None:
            continue

        remaining_refs = int(
            await session.scalar(
                select(func.count(Document.id)).where(
                    or_(
                        Document.stored_file_id == file_id,
                        Document.answer_key_file_id == file_id,
                    )
                )
            )
            or 0
        )
        if remaining_refs == 0:
            orphan_storage_keys.append(stored_file.storage_key)
            await session.delete(stored_file)
            await session.flush()

    return orphan_storage_keys


class DocumentRepository:
    """SQLAlchemy repository for ``stored_files``, ``documents``, and ``document_chunks``."""

    async def get_or_create_stored_file(
        self,
        session: AsyncSession,
        *,
        sha256: str,
        storage_key: str,
        mime_type: str,
        size_bytes: int,
    ) -> StoredFile:
        """Idempotently register a Level-1 physical CAS blob using ``ON CONFLICT DO NOTHING``.

        Args:
            session (AsyncSession): Active database session.
            sha256 (str): Lowercase 64-character SHA-256 digest of the blob.
            storage_key (str): Canonical CAS key returned by ``StorageService.put_blob``.
            mime_type (str): Validated MIME type of the blob.
            size_bytes (int): Exact byte length of the blob.

        Returns:
            StoredFile: Persisted ``StoredFile`` row matching ``sha256``.
        """
        stmt = (
            pg_insert(StoredFile)
            .values(
                sha256=sha256,
                storage_key=storage_key,
                mime_type=mime_type,
                size_bytes=size_bytes,
            )
            .on_conflict_do_nothing(index_elements=["sha256"])
        )
        await session.execute(stmt)
        stored_file = await session.scalar(select(StoredFile).where(StoredFile.sha256 == sha256))
        if stored_file is None:  # pragma: no cover - guarded by unique upsert above
            raise RuntimeError(f"Failed to load stored_file for sha256='{sha256}'.")
        return stored_file

    async def get_by_exam_and_sha256(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        sha256: str,
    ) -> Document | None:
        """Look up an existing document in ``exam_id`` matching ``sha256`` (Level-2 dedup).

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Target exam UUID.
            sha256 (str): Lowercase 64-character SHA-256 digest.

        Returns:
            Document | None: Existing duplicate document row, or ``None``.
        """
        stmt = select(Document).where(Document.exam_id == exam_id, Document.sha256 == sha256)
        return await session.scalar(stmt)

    async def find_missing_topic_ids(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        topic_ids: list[UUID],
    ) -> list[UUID]:
        """Return any UUIDs from ``topic_ids`` that do not exist under ``exam_id``.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            topic_ids (list[UUID]): Candidate syllabus topic UUIDs to verify.

        Returns:
            list[UUID]: Subset of ``topic_ids`` absent from ``exam_id``.
        """
        if not topic_ids:
            return []
        existing = set(
            (
                await session.scalars(
                    select(SyllabusTopic.id).where(
                        SyllabusTopic.exam_id == exam_id,
                        SyllabusTopic.id.in_(topic_ids),
                    )
                )
            ).all()
        )
        return [tid for tid in topic_ids if tid not in existing]

    async def create_document(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        stored_file_id: UUID,
        doc_type: DocType,
        sha256: str,
        original_filename: str,
        work_title: str | None = None,
        author: str | None = None,
        board: str | None = None,
        exam_year: int | None = None,
        page_range_start: int | None = None,
        page_range_end: int | None = None,
        default_topic_ids: list[UUID] | None = None,
        answer_key_file_id: UUID | None = None,
        answer_key_raw_text: str | None = None,
    ) -> Document:
        """Insert and flush a new ``Document`` row in ``pending`` status.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Tenant owner identifier.
            exam_id (UUID): Owning exam UUID.
            stored_file_id (UUID): Level-1 ``stored_files.id`` of the primary file.
            doc_type (DocType): Logical document type.
            sha256 (str): Primary blob SHA-256 digest.
            original_filename (str): Sanitized uploaded filename.
            work_title (str | None, optional): Optional title for citations.
            author (str | None, optional): Optional author name.
            board (str | None, optional): Optional examination board.
            exam_year (int | None, optional): Optional exam year.
            page_range_start (int | None, optional): Optional 1-based start page.
            page_range_end (int | None, optional): Optional 1-based end page.
            default_topic_ids (list[UUID] | None, optional): Pre-selected syllabus topics.
            answer_key_file_id (UUID | None, optional): Optional attached answer-key blob ID.
            answer_key_raw_text (str | None, optional): Optional pasted answer-key text.

        Returns:
            Document: Newly flushed ``Document`` ORM instance.
        """
        document = Document(
            owner_id=owner_id,
            exam_id=exam_id,
            stored_file_id=stored_file_id,
            answer_key_file_id=answer_key_file_id,
            answer_key_raw_text=answer_key_raw_text,
            doc_type=doc_type.value,
            sha256=sha256,
            original_filename=original_filename,
            work_title=work_title,
            author=author,
            board=board,
            exam_year=exam_year,
            page_range_start=page_range_start,
            page_range_end=page_range_end,
            default_topic_ids=[str(tid) for tid in (default_topic_ids or [])],
            status=DocumentStatus.PENDING.value,
        )
        session.add(document)
        await session.flush()
        return document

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
    ) -> tuple[list[tuple[Document, StoredFile]], int]:
        """List owner-scoped documents for an exam with optional type/status filters.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            doc_type (DocType | None, optional): Filter by document type.
            status (DocumentStatus | None, optional): Filter by ingestion status.
            page (int, optional): 1-based page number. Defaults to ``1``.
            page_size (int, optional): Items per page. Defaults to ``20``.

        Returns:
            tuple[list[tuple[Document, StoredFile]], int]: Page of ``(Document, StoredFile)``
                pairs and total matching row count.
        """
        conditions: list[Any] = [
            Document.owner_id == owner_id,
            Document.exam_id == exam_id,
        ]
        if doc_type is not None:
            conditions.append(Document.doc_type == doc_type.value)
        if status is not None:
            conditions.append(Document.status == status.value)

        total = int(await session.scalar(select(func.count(Document.id)).where(*conditions)) or 0)
        offset = (page - 1) * page_size
        stmt = (
            select(Document, StoredFile)
            .join(StoredFile, Document.stored_file_id == StoredFile.id)
            .where(*conditions)
            .order_by(Document.created_at.desc(), Document.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = [(row[0], row[1]) for row in (await session.execute(stmt)).all()]
        return rows, total

    async def get_document(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        document_id: UUID,
    ) -> tuple[Document, StoredFile] | None:
        """Fetch a single owner-scoped document and its physical ``StoredFile`` metadata.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID): Target document UUID.

        Returns:
            tuple[Document, StoredFile] | None: Matching pair, or ``None`` if not found.
        """
        stmt = (
            select(Document, StoredFile)
            .join(StoredFile, Document.stored_file_id == StoredFile.id)
            .where(
                Document.id == document_id,
                Document.exam_id == exam_id,
                Document.owner_id == owner_id,
            )
        )
        row = (await session.execute(stmt)).first()
        if row is None:
            return None
        return row[0], row[1]

    async def get_document_counts(
        self,
        session: AsyncSession,
        *,
        document_id: UUID,
    ) -> tuple[int, int]:
        """Count extracted bibliographic chunks and past-exam questions for ``document_id``.

        Args:
            session (AsyncSession): Active database session.
            document_id (UUID): Target document UUID.

        Returns:
            tuple[int, int]: Pair ``(chunk_count, past_question_count)``.
        """
        chunk_count = int(
            await session.scalar(
                select(func.count(DocumentChunk.id)).where(DocumentChunk.document_id == document_id)
            )
            or 0
        )
        pq_count = int(
            await session.scalar(
                select(func.count(PastQuestion.id)).where(PastQuestion.document_id == document_id)
            )
            or 0
        )
        return chunk_count, pq_count

    async def list_document_point_ids(
        self,
        session: AsyncSession,
        *,
        document_id: UUID,
    ) -> tuple[list[UUID], list[UUID]]:
        """Return chunk and past-question UUIDs belonging to ``document_id`` for vector sync.

        Args:
            session (AsyncSession): Active database session.
            document_id (UUID): Target document UUID.

        Returns:
            tuple[list[UUID], list[UUID]]: Pair ``(chunk_ids, past_question_ids)``.
        """
        chunk_ids = list(
            (
                await session.scalars(
                    select(DocumentChunk.id).where(DocumentChunk.document_id == document_id)
                )
            ).all()
        )
        pq_ids = list(
            (
                await session.scalars(
                    select(PastQuestion.id).where(PastQuestion.document_id == document_id)
                )
            ).all()
        )
        return chunk_ids, pq_ids

    async def list_chunks(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        document_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[DocumentChunk], dict[UUID, list[UUID]], int]:
        """List paginated bibliographic chunks for ``document_id`` with linked syllabus topics.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            document_id (UUID): Target document UUID.
            page (int, optional): 1-based page index. Defaults to ``1``.
            page_size (int, optional): Items per page. Defaults to ``20``.

        Returns:
            tuple[list[DocumentChunk], dict[UUID, list[UUID]], int]: Page of chunks, mapping from
                ``chunk_id`` to linked ``topic_ids``, and total chunk count.
        """
        total = int(
            await session.scalar(
                select(func.count(DocumentChunk.id)).where(
                    DocumentChunk.exam_id == exam_id,
                    DocumentChunk.document_id == document_id,
                )
            )
            or 0
        )
        offset = (page - 1) * page_size
        chunks = list(
            (
                await session.scalars(
                    select(DocumentChunk)
                    .where(
                        DocumentChunk.exam_id == exam_id,
                        DocumentChunk.document_id == document_id,
                    )
                    .order_by(DocumentChunk.chunk_index.asc())
                    .offset(offset)
                    .limit(page_size)
                )
            ).all()
        )
        if not chunks:
            return [], {}, total

        chunk_ids = [chunk.id for chunk in chunks]
        link_rows = (
            await session.execute(
                select(ChunkTopic.chunk_id, ChunkTopic.topic_id).where(
                    ChunkTopic.chunk_id.in_(chunk_ids)
                )
            )
        ).all()
        topics_by_chunk: dict[UUID, list[UUID]] = defaultdict(list)
        for chunk_id, topic_id in link_rows:
            topics_by_chunk[chunk_id].append(topic_id)

        return chunks, dict(topics_by_chunk), total

    async def update_document(
        self,
        session: AsyncSession,
        *,
        document: Document,
        data: DocumentUpdate,
    ) -> Document:
        """Apply partial metadata updates onto ``document`` and flush.

        Args:
            session (AsyncSession): Active database session.
            document (Document): Loaded ``Document`` ORM instance.
            data (DocumentUpdate): Partial update payload.

        Returns:
            Document: Updated and flushed ``Document`` ORM instance.
        """
        for field_name in data.model_fields_set:
            value = getattr(data, field_name)
            if field_name == "default_topic_ids" and value is not None:
                value = [str(tid) for tid in value]
            setattr(document, field_name, value)
        document.updated_at = utc_now()
        await session.flush()
        return document

    async def reset_for_reprocess(
        self,
        session: AsyncSession,
        *,
        document: Document,
    ) -> None:
        """Purge previously extracted chunks/past questions and reset document status to pending.

        Args:
            session (AsyncSession): Active database session.
            document (Document): Target document being reprocessed.
        """
        await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document.id))
        await session.execute(delete(PastQuestion).where(PastQuestion.document_id == document.id))
        document.status = DocumentStatus.PENDING.value
        document.error_message = None
        document.vlm_pages_used = 0
        document.updated_at = utc_now()
        await session.flush()

    async def delete_document_and_collect_orphans(
        self,
        session: AsyncSession,
        *,
        document: Document,
    ) -> list[str]:
        """Delete a document row and garbage-collect any unreferenced ``stored_files`` rows.

        Args:
            session (AsyncSession): Active database session.
            document (Document): Loaded ``Document`` ORM instance to delete.

        Returns:
            list[str]: Orphan physical ``storage_key`` entries to remove post-commit.
        """
        candidate_ids: list[UUID] = [document.stored_file_id]
        if document.answer_key_file_id is not None:
            candidate_ids.append(document.answer_key_file_id)

        await session.delete(document)
        await session.flush()
        return await collect_orphan_stored_files(session, candidate_ids)

    async def list_exam_blob_references(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
    ) -> tuple[list[UUID], list[UUID]]:
        """Collect all document IDs and referenced ``stored_files.id`` values for an exam.

        Used before cascading exam deletion so orphan physical blobs and derived directories
        can be cleaned safely after transaction commit.

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Target exam UUID about to be deleted.

        Returns:
            tuple[list[UUID], list[UUID]]: Pair ``(document_ids, candidate_stored_file_ids)``.
        """
        rows = (
            await session.execute(
                select(
                    Document.id,
                    Document.stored_file_id,
                    Document.answer_key_file_id,
                ).where(Document.exam_id == exam_id)
            )
        ).all()
        document_ids: list[UUID] = []
        file_ids: list[UUID] = []
        for doc_id, primary_id, answer_key_id in rows:
            document_ids.append(doc_id)
            file_ids.append(primary_id)
            if answer_key_id is not None:
                file_ids.append(answer_key_id)
        return document_ids, file_ids
