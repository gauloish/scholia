"""Pydantic schemas for document lifecycle, chunk inspection, and async ingestion handoff.

Implements Section 2.4 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scholia.db.base import DocType, DocumentStatus
from scholia.db.models.document import Document, DocumentChunk, StoredFile
from scholia.modules.jobs.schemas import JobRead


class DocumentRead(BaseModel):
    """Canonical summary representation of a logical document attached to an exam.

    Attributes:
        id (UUID): Logical document identifier.
        exam_id (UUID): Owning exam UUID.
        doc_type (DocType): Document class driving the ingestion pipeline.
        sha256 (str): Lowercase 64-character SHA-256 hash of the primary blob.
        original_filename (str): Original uploaded filename.
        mime_type (str): Validated MIME type of the primary stored blob.
        size_bytes (int): Exact byte size of the primary stored blob.
        work_title (str | None): Optional title used in bibliographic scholia citations.
        author (str | None): Optional author or organizer name.
        board (str | None): Optional examination board (for ``past_exam``).
        exam_year (int | None): Optional exam year (for ``past_exam``).
        page_range_start (int | None): Optional 1-based start page filter.
        page_range_end (int | None): Optional 1-based end page filter.
        default_topic_ids (list[UUID]): Pre-selected syllabus topic UUIDs linked on upload.
        status (DocumentStatus): Consolidated ingestion lifecycle status.
        total_pages (int | None): Total page count detected during parsing.
        vlm_pages_used (int): Pages processed via selective multimodal VLM fallback.
        error_message (str | None): Summary of the latest ingestion failure if failed.
        has_answer_key (bool): Whether an answer key file or text was attached.
        created_at (datetime): UTC creation timestamp.
        updated_at (datetime): Last UTC modification timestamp.
    """

    id: UUID
    exam_id: UUID
    doc_type: DocType
    sha256: str
    original_filename: str
    mime_type: str
    size_bytes: int
    work_title: str | None
    author: str | None
    board: str | None
    exam_year: int | None
    page_range_start: int | None
    page_range_end: int | None
    default_topic_ids: list[UUID]
    status: DocumentStatus
    total_pages: int | None
    vlm_pages_used: int
    error_message: str | None
    has_answer_key: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_pair(cls, document: Document, stored_file: StoredFile) -> DocumentRead:
        """Build a ``DocumentRead`` combining logical ``Document`` and physical ``StoredFile``.

        Args:
            document (Document): Persisted logical document ORM row.
            stored_file (StoredFile): Associated Level-1 CAS ``StoredFile`` row.

        Returns:
            DocumentRead: Serialized document summary.
        """
        return cls(
            id=document.id,
            exam_id=document.exam_id,
            doc_type=DocType(document.doc_type),
            sha256=document.sha256,
            original_filename=document.original_filename,
            mime_type=stored_file.mime_type,
            size_bytes=stored_file.size_bytes,
            work_title=document.work_title,
            author=document.author,
            board=document.board,
            exam_year=document.exam_year,
            page_range_start=document.page_range_start,
            page_range_end=document.page_range_end,
            default_topic_ids=[UUID(tid) for tid in document.default_topic_ids],
            status=DocumentStatus(document.status),
            total_pages=document.total_pages,
            vlm_pages_used=document.vlm_pages_used,
            error_message=document.error_message,
            has_answer_key=bool(
                document.answer_key_file_id is not None
                or (document.answer_key_raw_text and document.answer_key_raw_text.strip())
            ),
            created_at=document.created_at,
            updated_at=document.updated_at,
        )


class DocumentDetail(DocumentRead):
    """Detailed document view including extracted chunk and past-question counts.

    Attributes:
        chunk_count (int): Total persisted bibliographic chunks extracted from this document.
        past_question_count (int): Total persisted past-exam questions extracted from this doc.
    """

    chunk_count: int = Field(default=0, ge=0)
    past_question_count: int = Field(default=0, ge=0)


class DocumentUploadResponse(BaseModel):
    """Asynchronous ``202 Accepted`` response returned on document upload and reprocess.

    Attributes:
        document (DocumentRead): Persisted logical document row in ``pending`` status.
        job (JobRead): Enqueued ``ingest_*`` background job tracking extraction progress.
    """

    document: DocumentRead
    job: JobRead


class DocumentUpdate(BaseModel):
    """Partial metadata update payload for ``PATCH /api/v1/exams/{exam_id}/documents/{doc_id}``.

    Attributes:
        work_title (str | None): Updated or cleared work title for scholia citations.
        author (str | None): Updated or cleared author name.
        board (str | None): Updated or cleared examination board.
        exam_year (int | None): Updated or cleared exam year (``1990..2100``).
        default_topic_ids (list[UUID] | None): Replacement list of linked syllabus topic UUIDs.
    """

    work_title: str | None = Field(default=None, max_length=300)
    author: str | None = Field(default=None, max_length=200)
    board: str | None = Field(default=None, max_length=150)
    exam_year: int | None = Field(default=None, ge=1990, le=2100)
    default_topic_ids: list[UUID] | None = None

    @model_validator(mode="after")
    def reject_null_default_topic_ids(self) -> DocumentUpdate:
        """Reject explicit ``null`` for ``default_topic_ids`` (must be a list when present).

        Returns:
            DocumentUpdate: Validated partial update payload.

        Raises:
            ValueError: If ``default_topic_ids`` is explicitly set to ``None``.
        """
        if "default_topic_ids" in self.model_fields_set and self.default_topic_ids is None:
            raise ValueError("Field 'default_topic_ids' cannot be null; pass an empty list [].")
        return self


class DocumentChunkRead(BaseModel):
    """Bibliographic chunk representation returned by ``GET .../documents/{id}/chunks``.

    Attributes:
        id (UUID): Unique chunk identifier (mirrored 1:1 with Qdrant ``point_id``).
        exam_id (UUID): Owning exam UUID.
        document_id (UUID): Source document UUID.
        chunk_index (int): Zero-based ordinal index of the chunk within the document.
        content (str): Clean Markdown/LaTeX chunk text used for scholia grounding.
        content_hash (str): SHA-256 digest of the normalized chunk text.
        token_count (int): Estimated token count of the chunk.
        work_title (str): Work title displayed in citations.
        author (str | None): Author name if available.
        chapter (str | None): Chapter heading extracted via TOC/structure.
        section (str | None): Immediate section heading if available.
        page_start (int | None): 1-based starting page number.
        page_end (int | None): 1-based ending page number.
        is_active (bool): Whether the chunk is active for retrieval and grounding.
        topic_ids (list[UUID]): Linked syllabus topic UUIDs.
        created_at (datetime): UTC creation timestamp.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    exam_id: UUID
    document_id: UUID
    chunk_index: int
    content: str
    content_hash: str
    token_count: int
    work_title: str
    author: str | None
    chapter: str | None
    section: str | None
    page_start: int | None
    page_end: int | None
    is_active: bool
    topic_ids: list[UUID]
    created_at: datetime

    @classmethod
    def from_orm_chunk(cls, chunk: DocumentChunk, topic_ids: list[UUID]) -> DocumentChunkRead:
        """Construct a ``DocumentChunkRead`` from a ``DocumentChunk`` row and its linked topics.

        Args:
            chunk (DocumentChunk): Persisted ``DocumentChunk`` ORM row.
            topic_ids (list[UUID]): Ordered syllabus topic UUIDs associated with ``chunk``.

        Returns:
            DocumentChunkRead: Serialized chunk payload for inspection APIs.
        """
        return cls(
            id=chunk.id,
            exam_id=chunk.exam_id,
            document_id=chunk.document_id,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
            content_hash=chunk.content_hash,
            token_count=chunk.token_count,
            work_title=chunk.work_title,
            author=chunk.author,
            chapter=chunk.chapter,
            section=chunk.section,
            page_start=chunk.page_start,
            page_end=chunk.page_end,
            is_active=chunk.is_active,
            topic_ids=topic_ids,
            created_at=chunk.created_at,
        )
