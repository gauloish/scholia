from __future__ import annotations

import hashlib
import io
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import UploadFile
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from tests.fakes.storage import InMemoryStorageService

from scholia.core.config import Settings
from scholia.core.dependencies import get_document_service
from scholia.core.errors import (
    FileTooLargeError,
    InvalidPageRangeError,
    ScholiaError,
    UnsupportedMediaTypeError,
)
from scholia.db.base import DocType, DocumentStatus, JobStatus, JobType, utc_now
from scholia.db.models.document import Document, DocumentChunk, StoredFile
from scholia.db.models.exam import Exam
from scholia.db.models.operations import Job
from scholia.db.session import get_db_session
from scholia.main import create_app
from scholia.modules.documents.schemas import DocumentUpdate
from scholia.modules.documents.service import DocumentService
from scholia.modules.documents.validation import (
    parse_topic_ids_form_field,
    read_and_validate_upload,
    resolve_and_validate_mime,
    sanitize_filename,
    validate_page_range,
)

VALID_PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def test_sanitize_filename_strips_paths_and_handles_blank() -> None:
    assert sanitize_filename("../../etc/passwd.pdf") == "passwd.pdf"
    assert sanitize_filename(r"C:\docs\book.pdf") == "book.pdf"
    assert sanitize_filename("   ") == "upload.bin"
    assert sanitize_filename("..") == "upload.bin"
    assert len(sanitize_filename("a" * 300 + ".pdf")) == 255


def test_resolve_and_validate_mime_checks_allowed_types_and_magic_bytes() -> None:
    assert (
        resolve_and_validate_mime(
            content_type="application/pdf",
            filename="livro.pdf",
            data=VALID_PDF_BYTES,
        )
        == "application/pdf"
    )
    # Generic octet-stream falls back to extension if magic matches
    assert (
        resolve_and_validate_mime(
            content_type="application/octet-stream",
            filename="edital.md",
            data=b"# Ementa\n- Topico 1\n",
        )
        == "text/markdown"
    )
    assert (
        resolve_and_validate_mime(
            content_type="text/plain; charset=utf-8",
            filename="notes.txt",
            data=b"Conteudo texto simples",
        )
        == "text/plain"
    )
    # CSV allowed only for answer_key_file
    with pytest.raises(UnsupportedMediaTypeError):
        resolve_and_validate_mime(
            content_type="text/csv",
            filename="gabarito.csv",
            data=b"questao,gabarito\n1,A\n",
            allow_csv=False,
        )
    assert (
        resolve_and_validate_mime(
            content_type="text/csv",
            filename="gabarito.csv",
            data=b"questao,gabarito\n1,A\n",
            allow_csv=True,
        )
        == "text/csv"
    )

    # Spoofed PDF without %PDF- magic header must be rejected
    with pytest.raises(UnsupportedMediaTypeError):
        resolve_and_validate_mime(
            content_type="application/pdf",
            filename="fake.pdf",
            data=b"\x89PNG\r\n\x1a\nnot a pdf",
        )

    # Binary payload disguised as text/plain must be rejected
    with pytest.raises(UnsupportedMediaTypeError):
        resolve_and_validate_mime(
            content_type="text/plain",
            filename="evil.txt",
            data=b"hello\x00world",
        )
    with pytest.raises(UnsupportedMediaTypeError):
        resolve_and_validate_mime(
            content_type="text/markdown",
            filename="zip.md",
            data=b"PK\x03\x04ziparchive",
        )

    # Empty payload raises 422 validation error
    with pytest.raises(ScholiaError) as exc_info:
        resolve_and_validate_mime(content_type="text/plain", filename="empty.txt", data=b"")
    assert exc_info.value.status_code == 422


async def test_read_and_validate_upload_enforces_size_cap() -> None:
    oversized = UploadFile(
        file=io.BytesIO(b"A" * (2 * 1024 * 1024)),
        filename="huge.txt",
        headers=Headers({"content-type": "text/plain"}),
    )
    with pytest.raises(FileTooLargeError):
        await read_and_validate_upload(oversized, max_file_size_mb=1)

    valid = UploadFile(
        file=io.BytesIO(VALID_PDF_BYTES),
        filename="book.pdf",
        headers=Headers({"content-type": "application/pdf"}),
    )
    validated = await read_and_validate_upload(valid, max_file_size_mb=5)
    assert validated.mime_type == "application/pdf"
    assert validated.filename == "book.pdf"


def test_validate_page_range_and_parse_topic_ids() -> None:
    assert validate_page_range(None, None) == (None, None)
    assert validate_page_range(1, 10) == (1, 10)
    assert validate_page_range(5, 5) == (5, 5)

    with pytest.raises(InvalidPageRangeError):
        validate_page_range(0, 5)
    with pytest.raises(InvalidPageRangeError):
        validate_page_range(1, 0)
    with pytest.raises(InvalidPageRangeError):
        validate_page_range(10, 5)

    u1, u2 = uuid4(), uuid4()
    assert parse_topic_ids_form_field(None) == []
    assert parse_topic_ids_form_field([f'["{u1}", "{u2}", "{u1}"]']) == [u1, u2]
    assert parse_topic_ids_form_field([f"{u1},{u2}"]) == [u1, u2]
    assert parse_topic_ids_form_field([str(u1), str(u2)]) == [u1, u2]

    with pytest.raises(ScholiaError):
        parse_topic_ids_form_field(["[not-json"])
    with pytest.raises(ScholiaError):
        parse_topic_ids_form_field(['{"a": 1}'])
    with pytest.raises(ScholiaError):
        parse_topic_ids_form_field(["[123]"])
    with pytest.raises(ScholiaError):
        parse_topic_ids_form_field(["not-a-uuid"])

    with pytest.raises(ValidationError):
        DocumentUpdate(default_topic_ids=None)


class _DummySession:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


async def _dummy_db_session() -> AsyncIterator[AsyncSession]:
    yield _DummySession()  # type: ignore[misc]


class _FakeExamRepo:
    def __init__(self, exam: Exam) -> None:
        self._exams = {exam.id: exam}

    async def get_by_id(self, _session: Any, *, owner_id: UUID, exam_id: UUID) -> Exam | None:
        exam = self._exams.get(exam_id)
        if exam is None or exam.owner_id != owner_id:
            return None
        return exam


class _FakeJobRepo:
    async def create_job(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        job_type: JobType,
        exam_id: UUID | None = None,
        payload_json: dict[str, Any] | None = None,
        priority: int = 0,
        max_attempts: int = 3,
        stage_code: str | None = "queued",
        stage_message: str | None = None,
    ) -> Job:
        now = utc_now()
        return Job(
            id=uuid4(),
            owner_id=owner_id,
            exam_id=exam_id,
            job_type=job_type.value,
            status=JobStatus.PENDING.value,
            priority=priority,
            progress_current=0,
            progress_total=0,
            stage_code=stage_code,
            stage_message=stage_message,
            payload_json=payload_json or {},
            result_json=None,
            error_code=None,
            error_message=None,
            attempts=0,
            max_attempts=max_attempts,
            next_run_at=now,
            locked_by=None,
            locked_at=None,
            heartbeat_at=None,
            cancel_requested=False,
            completed_at=None,
            created_at=now,
            updated_at=now,
        )


class _FakeDocumentRepo:
    def __init__(self, valid_topic_ids: set[UUID]) -> None:
        self.valid_topic_ids = valid_topic_ids
        self.stored_files: dict[str, StoredFile] = {}
        self.stored_by_id: dict[UUID, StoredFile] = {}
        self.documents: dict[UUID, Document] = {}
        self.chunks: dict[UUID, list[DocumentChunk]] = {}

    async def get_or_create_stored_file(
        self,
        _session: Any,
        *,
        sha256: str,
        storage_key: str,
        mime_type: str,
        size_bytes: int,
    ) -> StoredFile:
        if sha256 not in self.stored_files:
            sf = StoredFile(
                id=uuid4(),
                sha256=sha256,
                storage_key=storage_key,
                mime_type=mime_type,
                size_bytes=size_bytes,
                created_at=utc_now(),
            )
            self.stored_files[sha256] = sf
            self.stored_by_id[sf.id] = sf
        return self.stored_files[sha256]

    async def get_by_exam_and_sha256(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        sha256: str,
    ) -> Document | None:
        for doc in self.documents.values():
            if doc.exam_id == exam_id and doc.sha256 == sha256:
                return doc
        return None

    async def find_missing_topic_ids(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        topic_ids: list[UUID],
    ) -> list[UUID]:
        return [tid for tid in topic_ids if tid not in self.valid_topic_ids]

    async def create_document(
        self,
        _session: Any,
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
        now = utc_now()
        doc = Document(
            id=uuid4(),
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
            default_topic_ids=[str(t) for t in (default_topic_ids or [])],
            status=DocumentStatus.PENDING.value,
            total_pages=None,
            vlm_pages_used=0,
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        self.documents[doc.id] = doc
        return doc

    async def list_documents(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID,
        doc_type: DocType | None = None,
        status: DocumentStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[Document, StoredFile]], int]:
        rows = [
            (doc, self.stored_by_id[doc.stored_file_id])
            for doc in self.documents.values()
            if doc.owner_id == owner_id
            and doc.exam_id == exam_id
            and (doc_type is None or doc.doc_type == doc_type.value)
            and (status is None or doc.status == status.value)
        ]
        return rows[(page - 1) * page_size : page * page_size], len(rows)

    async def get_document(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID,
        document_id: UUID,
    ) -> tuple[Document, StoredFile] | None:
        doc = self.documents.get(document_id)
        if doc is None or doc.owner_id != owner_id or doc.exam_id != exam_id:
            return None
        return doc, self.stored_by_id[doc.stored_file_id]

    async def get_document_counts(
        self,
        _session: Any,
        *,
        document_id: UUID,
    ) -> tuple[int, int]:
        return len(self.chunks.get(document_id, [])), 0

    async def list_chunks(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        document_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[DocumentChunk], dict[UUID, list[UUID]], int]:
        rows = self.chunks.get(document_id, [])
        return rows[(page - 1) * page_size : page * page_size], {}, len(rows)

    async def update_document(
        self,
        _session: Any,
        *,
        document: Document,
        data: DocumentUpdate,
    ) -> Document:
        for field_name in data.model_fields_set:
            val = getattr(data, field_name)
            if field_name == "default_topic_ids" and val is not None:
                val = [str(tid) for tid in val]
            setattr(document, field_name, val)
        document.updated_at = utc_now()
        return document

    async def reset_for_reprocess(self, _session: Any, *, document: Document) -> None:
        self.chunks.pop(document.id, None)
        document.status = DocumentStatus.PENDING.value
        document.error_message = None

    async def delete_document_and_collect_orphans(
        self,
        _session: Any,
        *,
        document: Document,
    ) -> list[str]:
        self.documents.pop(document.id, None)
        sf = self.stored_by_id[document.stored_file_id]
        return [sf.storage_key]


async def test_documents_router_lifecycle_unit() -> None:
    settings = Settings(app_env="test", upload_max_file_size_mb=5)
    owner_id = settings.default_local_user_id
    now = utc_now()
    exam = Exam(
        id=uuid4(),
        owner_id=owner_id,
        name="Exam Docs Unit",
        created_at=now,
        updated_at=now,
    )
    topic_id = uuid4()
    storage = InMemoryStorageService()
    doc_repo = _FakeDocumentRepo(valid_topic_ids={topic_id})
    service = DocumentService(
        storage=storage,
        document_repository=doc_repo,  # type: ignore[arg-type]
        exam_repository=_FakeExamRepo(exam),  # type: ignore[arg-type]
        job_repository=_FakeJobRepo(),  # type: ignore[arg-type]
    )

    app = create_app(settings, enable_db=False, storage_service=storage)
    app.dependency_overrides[get_document_service] = lambda: service
    app.dependency_overrides[get_db_session] = _dummy_db_session

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # Upload valid PDF bibliography -> 202 Accepted
        up_res = await client.post(
            f"/api/v1/exams/{exam.id}/documents",
            files={"file": ("manual.pdf", VALID_PDF_BYTES, "application/pdf")},
            data={
                "doc_type": "bibliography",
                "work_title": "Manual de Direito",
                "author": "Autor X",
                "topic_ids": str(topic_id),
                "page_range_start": "1",
                "page_range_end": "20",
            },
        )
        assert up_res.status_code == 202
        body = up_res.json()
        doc_id = UUID(body["document"]["id"])
        assert body["job"]["job_type"] == "ingest_bibliography"
        assert body["document"]["default_topic_ids"] == [str(topic_id)]

        # Duplicate in same exam -> 409 duplicate_document_in_exam
        dup_res = await client.post(
            f"/api/v1/exams/{exam.id}/documents",
            files={"file": ("manual_copy.pdf", VALID_PDF_BYTES, "application/pdf")},
            data={"doc_type": "bibliography"},
        )
        assert dup_res.status_code == 409
        assert dup_res.json()["error_code"] == "duplicate_document_in_exam"
        assert dup_res.json()["meta"]["existing_document_id"] == str(doc_id)

        # Invalid page range -> 400 invalid_page_range
        bad_range = await client.post(
            f"/api/v1/exams/{exam.id}/documents",
            files={"file": ("other.md", b"# Edital", "text/markdown")},
            data={"doc_type": "syllabus", "page_range_start": "10", "page_range_end": "5"},
        )
        assert bad_range.status_code == 400
        assert bad_range.json()["error_code"] == "invalid_page_range"

        # Unknown topic_id -> 404 resource_not_found
        bad_topic = await client.post(
            f"/api/v1/exams/{exam.id}/documents",
            files={"file": ("other.md", b"# Edital", "text/markdown")},
            data={"doc_type": "syllabus", "topic_ids": str(uuid4())},
        )
        assert bad_topic.status_code == 404

        # List, get detail, list chunks, patch, reprocess, delete
        list_res = await client.get(f"/api/v1/exams/{exam.id}/documents")
        assert list_res.status_code == 200
        assert list_res.json()["total"] == 1

        chunk = DocumentChunk(
            id=uuid4(),
            exam_id=exam.id,
            document_id=doc_id,
            chunk_index=0,
            content="Trecho 1",
            content_hash=hashlib.sha256(b"t1").hexdigest(),
            token_count=10,
            work_title="Manual de Direito",
            author="Autor X",
            chapter="Cap 1",
            section=None,
            page_start=1,
            page_end=2,
            is_active=True,
            created_at=now,
        )
        doc_repo.chunks[doc_id] = [chunk]

        detail_res = await client.get(f"/api/v1/exams/{exam.id}/documents/{doc_id}")
        assert detail_res.status_code == 200
        assert detail_res.json()["chunk_count"] == 1

        chunks_res = await client.get(f"/api/v1/exams/{exam.id}/documents/{doc_id}/chunks")
        assert chunks_res.status_code == 200
        assert chunks_res.json()["total"] == 1
        assert chunks_res.json()["items"][0]["content"] == "Trecho 1"

        patch_res = await client.patch(
            f"/api/v1/exams/{exam.id}/documents/{doc_id}",
            json={"work_title": "Manual Atualizado", "default_topic_ids": [str(topic_id)]},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["work_title"] == "Manual Atualizado"

        reproc_res = await client.post(f"/api/v1/exams/{exam.id}/documents/{doc_id}/reprocess")
        assert reproc_res.status_code == 202
        assert reproc_res.json()["job"]["payload_json"]["reprocess"] is True

        del_res = await client.delete(f"/api/v1/exams/{exam.id}/documents/{doc_id}")
        assert del_res.status_code == 204
        assert (await client.get(f"/api/v1/exams/{exam.id}/documents/{doc_id}")).status_code == 404
