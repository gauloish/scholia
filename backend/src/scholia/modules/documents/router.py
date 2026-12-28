"""FastAPI router exposing multipart document upload, deduplication, chunk inspection, and GC.

Implements Section 2.4 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.auth import CurrentUserId
from scholia.core.config import Settings
from scholia.core.dependencies import get_app_settings, get_document_service
from scholia.core.errors import ProblemDetail
from scholia.core.schemas import PaginatedResponse
from scholia.db.base import DocType, DocumentStatus
from scholia.db.session import get_db_session
from scholia.modules.documents.schemas import (
    DocumentChunkRead,
    DocumentDetail,
    DocumentRead,
    DocumentUpdate,
    DocumentUploadResponse,
)
from scholia.modules.documents.service import DocumentService
from scholia.modules.documents.validation import (
    parse_topic_ids_form_field,
    read_and_validate_upload,
)

router = APIRouter(prefix="/exams/{exam_id}/documents", tags=["documents"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
DocumentServiceDep = Annotated[DocumentService, Depends(get_document_service)]
AppSettingsDep = Annotated[Settings, Depends(get_app_settings)]


@router.get(
    "",
    operation_id="listDocuments",
    response_model=PaginatedResponse[DocumentRead],
    responses={404: {"model": ProblemDetail}},
    summary="List documents attached to an exam",
)
async def list_documents(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    document_service: DocumentServiceDep,
    doc_type: Annotated[DocType | None, Query()] = None,
    doc_status: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[DocumentRead]:
    """Return a paginated list of owner-scoped exam documents filterable by type and status.

    Args:
        exam_id (UUID): Owning exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        document_service (DocumentServiceDep): Domain document service.
        doc_type (DocType | None, optional): Filter by document type.
        doc_status (DocumentStatus | None, optional): Filter by ingestion status (query ``status``).
        page (int, optional): 1-based page number (``>= 1``). Defaults to ``1``.
        page_size (int, optional): Items per page (``1..100``). Defaults to ``20``.

    Returns:
        PaginatedResponse[DocumentRead]: Paginated list of exam documents.
    """
    return await document_service.list_documents(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        doc_type=doc_type,
        status=doc_status,
        page=page,
        page_size=page_size,
    )


@router.post(
    "",
    operation_id="uploadDocument",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentUploadResponse,
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
        409: {"model": ProblemDetail},
        413: {"model": ProblemDetail},
        415: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
        503: {"model": ProblemDetail},
    },
    summary="Upload a syllabus, bibliography, or past exam document for async ingestion",
)
async def upload_document(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    document_service: DocumentServiceDep,
    settings: AppSettingsDep,
    file: Annotated[UploadFile, File()],
    doc_type: Annotated[DocType, Form()],
    work_title: Annotated[str | None, Form()] = None,
    author: Annotated[str | None, Form()] = None,
    board: Annotated[str | None, Form()] = None,
    exam_year: Annotated[int | None, Form(ge=1990, le=2100)] = None,
    page_range_start: Annotated[int | None, Form()] = None,
    page_range_end: Annotated[int | None, Form()] = None,
    topic_ids: Annotated[list[str] | None, Form()] = None,
    answer_key_file: Annotated[UploadFile | None, File()] = None,
    answer_key_text: Annotated[str | None, Form()] = None,
    allow_vlm_fallback: Annotated[bool, Form()] = True,
) -> DocumentUploadResponse:
    """Validate a multipart upload, persist CAS blobs with 2-level dedup, and enqueue ingestion.

    Args:
        exam_id (UUID): Target exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        document_service (DocumentServiceDep): Domain document service.
        settings (AppSettingsDep): Runtime settings providing upload size limits and retry caps.
        file (UploadFile): Primary uploaded file (PDF, Markdown, or plain text).
        doc_type (DocType): Logical document type (``syllabus``, ``bibliography``, ``past_exam``).
        work_title (str | None, optional): Optional title used in bibliographic citations.
        author (str | None, optional): Optional author or organizer name.
        board (str | None, optional): Optional examination board (for ``past_exam``).
        exam_year (int | None, optional): Optional exam year (``1990..2100``).
        page_range_start (int | None, optional): Optional 1-based inclusive start page.
        page_range_end (int | None, optional): Optional 1-based inclusive end page.
        topic_ids (list[str] | None, optional): Optional topic UUIDs (JSON array, CSV, or repeated).
        answer_key_file (UploadFile | None, optional): Optional separate answer-key file
            (PDF, Markdown, plain text, or CSV).
        answer_key_text (str | None, optional): Optional pasted answer-key text.
        allow_vlm_fallback (bool, optional): Whether selective VLM fallback is enabled.
            Defaults to ``True``.

    Returns:
        DocumentUploadResponse: Created ``document`` record and enqueued ``ingest_*`` ``job``.
    """
    parsed_topic_ids = parse_topic_ids_form_field(topic_ids)
    validated_primary = await read_and_validate_upload(
        file,
        max_file_size_mb=settings.upload_max_file_size_mb,
        allow_csv=False,
    )
    validated_answer_key = None
    if answer_key_file is not None and (answer_key_file.filename or "").strip():
        validated_answer_key = await read_and_validate_upload(
            answer_key_file,
            max_file_size_mb=settings.upload_max_file_size_mb,
            allow_csv=True,
        )

    return await document_service.upload_document(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        primary_file=validated_primary,
        doc_type=doc_type,
        work_title=work_title,
        author=author,
        board=board,
        exam_year=exam_year,
        page_range_start=page_range_start,
        page_range_end=page_range_end,
        topic_ids=parsed_topic_ids,
        answer_key_file=validated_answer_key,
        answer_key_text=answer_key_text,
        allow_vlm_fallback=allow_vlm_fallback,
        default_max_attempts=settings.job_default_max_attempts,
    )


@router.get(
    "/{document_id}",
    operation_id="getDocument",
    response_model=DocumentDetail,
    responses={404: {"model": ProblemDetail}},
    summary="Get document details and extraction metrics",
)
async def get_document(
    exam_id: UUID,
    document_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    document_service: DocumentServiceDep,
) -> DocumentDetail:
    """Return full document details alongside persisted chunk and past-question counts.

    Args:
        exam_id (UUID): Owning exam UUID.
        document_id (UUID): Target document UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        document_service (DocumentServiceDep): Domain document service.

    Returns:
        DocumentDetail: Document record enriched with extraction counts.
    """
    return await document_service.get_document(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=document_id,
    )


@router.get(
    "/{document_id}/chunks",
    operation_id="listDocumentChunks",
    response_model=PaginatedResponse[DocumentChunkRead],
    responses={404: {"model": ProblemDetail}},
    summary="List persisted bibliographic chunks for a document",
)
async def list_document_chunks(
    exam_id: UUID,
    document_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    document_service: DocumentServiceDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[DocumentChunkRead]:
    """Return paginated bibliographic chunks with scholia metadata and linked topic IDs.

    Args:
        exam_id (UUID): Owning exam UUID.
        document_id (UUID): Target document UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        document_service (DocumentServiceDep): Domain document service.
        page (int, optional): 1-based page number (``>= 1``). Defaults to ``1``.
        page_size (int, optional): Items per page (``1..100``). Defaults to ``20``.

    Returns:
        PaginatedResponse[DocumentChunkRead]: Paginated chunks ordered by ``chunk_index``.
    """
    return await document_service.list_chunks(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=document_id,
        page=page,
        page_size=page_size,
    )


@router.patch(
    "/{document_id}",
    operation_id="updateDocument",
    response_model=DocumentRead,
    responses={
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
    },
    summary="Update document bibliographic metadata or default syllabus topics",
)
async def update_document(
    exam_id: UUID,
    document_id: UUID,
    payload: DocumentUpdate,
    owner_id: CurrentUserId,
    session: DbSession,
    document_service: DocumentServiceDep,
) -> DocumentRead:
    """Apply partial updates to document metadata and pre-selected syllabus topics.

    Args:
        exam_id (UUID): Owning exam UUID.
        document_id (UUID): Target document UUID.
        payload (DocumentUpdate): Partial metadata update payload.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        document_service (DocumentServiceDep): Domain document service.

    Returns:
        DocumentRead: Updated document record.
    """
    return await document_service.update_document(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=document_id,
        data=payload,
    )


@router.post(
    "/{document_id}/reprocess",
    operation_id="reprocessDocument",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentUploadResponse,
    responses={
        404: {"model": ProblemDetail},
        503: {"model": ProblemDetail},
    },
    summary="Clear extracted artifacts and re-enqueue document ingestion",
)
async def reprocess_document(
    exam_id: UUID,
    document_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    document_service: DocumentServiceDep,
    settings: AppSettingsDep,
    allow_vlm_fallback: Annotated[bool, Query()] = True,
) -> DocumentUploadResponse:
    """Purge prior chunks/past questions for a document and enqueue a fresh ingestion job.

    Args:
        exam_id (UUID): Owning exam UUID.
        document_id (UUID): Target document UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        document_service (DocumentServiceDep): Domain document service.
        settings (AppSettingsDep): Runtime settings providing default job retry limits.
        allow_vlm_fallback (bool, optional): Whether selective VLM fallback is permitted.
            Defaults to ``True``.

    Returns:
        DocumentUploadResponse: Reset ``document`` record and newly enqueued ``job``.
    """
    return await document_service.reprocess_document(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=document_id,
        allow_vlm_fallback=allow_vlm_fallback,
        default_max_attempts=settings.job_default_max_attempts,
    )


@router.delete(
    "/{document_id}",
    operation_id="deleteDocument",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"model": ProblemDetail}},
    summary="Delete a document and garbage-collect unreferenced CAS blobs",
)
async def delete_document(
    exam_id: UUID,
    document_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    document_service: DocumentServiceDep,
) -> Response:
    """Delete a logical document and remove any orphaned physical CAS blobs post-commit.

    Args:
        exam_id (UUID): Owning exam UUID.
        document_id (UUID): Target document UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        document_service (DocumentServiceDep): Domain document service.

    Returns:
        Response: Empty ``204 No Content`` response on success.
    """
    await document_service.delete_document(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=document_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
