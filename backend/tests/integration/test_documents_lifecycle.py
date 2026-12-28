from __future__ import annotations

import hashlib
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.fakes.storage import InMemoryStorageService

from scholia.core.config import Settings
from scholia.db.base import TopicLinkSource
from scholia.db.models import ChunkTopic, DocumentChunk, Exam, Job, StoredFile
from scholia.db.session import create_session_factory
from scholia.main import create_app

SHARED_PDF = b"%PDF-1.7\n% Shared textbook payload for two-level dedup test\n%%EOF\n"
PAST_EXAM_PDF = b"%PDF-1.7\n% Past exam booklet payload\n%%EOF\n"
ANSWER_KEY_CSV = b"question_number,correct_answer\n1,A\n2,C\n"


async def _cleanup(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    exam_ids: list[UUID],
    stored_file_ids: list[UUID],
) -> None:
    async with session_factory() as session:
        if exam_ids:
            await session.execute(delete(Exam).where(Exam.id.in_(exam_ids)))
        if stored_file_ids:
            await session.execute(delete(StoredFile).where(StoredFile.id.in_(stored_file_ids)))
        await session.commit()


@pytest.mark.integration
async def test_two_level_deduplication_shared_blob_and_safe_gc_across_exams(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    db_url = str(pg_engine.url.render_as_string(hide_password=False))
    owner_id = uuid4()
    other_owner_id = uuid4()
    storage = InMemoryStorageService()
    exam_ids: list[UUID] = []

    app = create_app(
        Settings(
            app_env="test",
            database_url=db_url,
            default_local_user_id=owner_id,
            upload_max_file_size_mb=1,
        ),
        enable_db=True,
        storage_service=storage,
    )
    app_other = create_app(
        Settings(
            app_env="test",
            database_url=db_url,
            default_local_user_id=other_owner_id,
        ),
        enable_db=True,
        storage_service=storage,
    )

    shared_sha = hashlib.sha256(SHARED_PDF).hexdigest()
    shared_key = f"blobs/{shared_sha[:2]}/{shared_sha}"

    try:
        async with (
            app.router.lifespan_context(app),
            app_other.router.lifespan_context(app_other),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
            AsyncClient(
                transport=ASGITransport(app=app_other), base_url="http://testserver"
            ) as client_other,
        ):
            exam_1_id = UUID(
                (await client.post("/api/v1/exams", json={"name": "Exam One"})).json()["id"]
            )
            exam_2_id = UUID(
                (await client.post("/api/v1/exams", json={"name": "Exam Two"})).json()["id"]
            )
            exam_ids.extend([exam_1_id, exam_2_id])

            # 1. Upload PDF into Exam 1 -> 202 Accepted + job enqueued
            up_1 = await client.post(
                f"/api/v1/exams/{exam_1_id}/documents",
                files={"file": ("textbook.pdf", SHARED_PDF, "application/pdf")},
                data={"doc_type": "bibliography", "work_title": "Livro Base"},
            )
            assert up_1.status_code == 202
            doc_1_id = UUID(up_1.json()["document"]["id"])
            job_1_id = UUID(up_1.json()["job"]["id"])
            assert up_1.json()["job"]["job_type"] == "ingest_bibliography"
            assert await storage.exists(shared_key) is True

            # Verify job exists in PostgreSQL
            async with session_factory() as session:
                job_row = await session.get(Job, job_1_id)
                assert job_row is not None
                assert job_row.payload_json["document_id"] == str(doc_1_id)

            # 2. Duplicate upload in the SAME exam -> 409 duplicate_document_in_exam
            dup_same = await client.post(
                f"/api/v1/exams/{exam_1_id}/documents",
                files={"file": ("renamed_copy.pdf", SHARED_PDF, "application/pdf")},
                data={"doc_type": "bibliography"},
            )
            assert dup_same.status_code == 409
            assert dup_same.json()["error_code"] == "duplicate_document_in_exam"
            assert dup_same.json()["meta"]["existing_document_id"] == str(doc_1_id)

            # 3. Same PDF uploaded into Exam 2 -> succeeds and shares 1 physical blob & stored_file
            up_2 = await client.post(
                f"/api/v1/exams/{exam_2_id}/documents",
                files={"file": ("textbook_exam2.pdf", SHARED_PDF, "application/pdf")},
                data={"doc_type": "bibliography", "work_title": "Livro Base (Exame 2)"},
            )
            assert up_2.status_code == 202
            doc_2_id = UUID(up_2.json()["document"]["id"])
            assert doc_2_id != doc_1_id

            async with session_factory() as session:
                sf_rows = list(
                    (
                        await session.scalars(
                            select(StoredFile).where(StoredFile.sha256 == shared_sha)
                        )
                    ).all()
                )
                assert len(sf_rows) == 1

            # Owner isolation on documents endpoints
            assert (
                await client_other.get(f"/api/v1/exams/{exam_1_id}/documents")
            ).status_code == 404
            assert (
                await client_other.get(f"/api/v1/exams/{exam_1_id}/documents/{doc_1_id}")
            ).status_code == 404

            # Simulate a derived artifact under doc_1
            derived_key = await storage.put_derived(doc_1_id, "page_1_img_0.png", b"png-bytes")
            assert await storage.exists(derived_key) is True

            # 4. Deleting Exam 1 removes doc_1's derived assets but PRESERVES shared physical blob
            del_exam_1 = await client.delete(f"/api/v1/exams/{exam_1_id}")
            assert del_exam_1.status_code == 204
            exam_ids.remove(exam_1_id)

            assert await storage.exists(derived_key) is False
            assert await storage.exists(shared_key) is True

            async with session_factory() as session:
                remaining_sf = await session.scalar(
                    select(StoredFile).where(StoredFile.sha256 == shared_sha)
                )
                assert remaining_sf is not None

            # 5. Deleting Exam 2 (last reference) removes BOTH stored_files row and physical blob
            del_exam_2 = await client.delete(f"/api/v1/exams/{exam_2_id}")
            assert del_exam_2.status_code == 204
            exam_ids.remove(exam_2_id)

            assert await storage.exists(shared_key) is False
            async with session_factory() as session:
                remaining_sf_after = await session.scalar(
                    select(StoredFile).where(StoredFile.sha256 == shared_sha)
                )
                assert remaining_sf_after is None
    finally:
        await _cleanup(session_factory, exam_ids=exam_ids, stored_file_ids=[])


@pytest.mark.integration
async def test_document_upload_validation_chunks_reprocess_and_delete_gc(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    db_url = str(pg_engine.url.render_as_string(hide_password=False))
    owner_id = uuid4()
    storage = InMemoryStorageService()
    exam_ids: list[UUID] = []

    app = create_app(
        Settings(
            app_env="test",
            database_url=db_url,
            default_local_user_id=owner_id,
            upload_max_file_size_mb=1,
        ),
        enable_db=True,
        storage_service=storage,
    )

    exam_pdf_sha = hashlib.sha256(PAST_EXAM_PDF).hexdigest()
    key_csv_sha = hashlib.sha256(ANSWER_KEY_CSV).hexdigest()
    exam_pdf_key = f"blobs/{exam_pdf_sha[:2]}/{exam_pdf_sha}"
    key_csv_key = f"blobs/{key_csv_sha[:2]}/{key_csv_sha}"

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            exam_id = UUID(
                (await client.post("/api/v1/exams", json={"name": "Past Exam Test"})).json()["id"]
            )
            exam_ids.append(exam_id)

            topic_id = UUID(
                (
                    await client.post(
                        f"/api/v1/exams/{exam_id}/syllabus/topics",
                        json={"title": "Direito Constitucional"},
                    )
                ).json()["id"]
            )

            # 1. Oversized upload -> 413 file_too_large
            big_res = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("big.txt", b"X" * (1024 * 1024 + 16), "text/plain")},
                data={"doc_type": "bibliography"},
            )
            assert big_res.status_code == 413
            assert big_res.json()["error_code"] == "file_too_large"

            # 2. Unsupported MIME / spoofed PDF -> 415 unsupported_media_type
            spoof_res = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("fake.pdf", b"not-a-pdf", "application/pdf")},
                data={"doc_type": "bibliography"},
            )
            assert spoof_res.status_code == 415
            assert spoof_res.json()["error_code"] == "unsupported_media_type"

            # 3. Past exam upload with separate CSV answer key file + page_range + topic_ids
            up_res = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={
                    "file": ("prova_2025.pdf", PAST_EXAM_PDF, "application/pdf"),
                    "answer_key_file": ("gabarito.csv", ANSWER_KEY_CSV, "text/csv"),
                },
                data={
                    "doc_type": "past_exam",
                    "board": "Cebraspe",
                    "exam_year": "2025",
                    "page_range_start": "1",
                    "page_range_end": "12",
                    "topic_ids": f'["{topic_id}"]',
                    "allow_vlm_fallback": "false",
                },
            )
            assert up_res.status_code == 202
            doc_id = UUID(up_res.json()["document"]["id"])
            assert up_res.json()["document"]["has_answer_key"] is True
            assert up_res.json()["job"]["job_type"] == "ingest_past_exam"
            assert up_res.json()["job"]["payload_json"]["allow_vlm_fallback"] is False
            assert await storage.exists(exam_pdf_key) is True
            assert await storage.exists(key_csv_key) is True

            # Seed a chunk linked to topic_id to test GET /chunks and reprocess cleanup
            async with session_factory() as session:
                chunk = DocumentChunk(
                    exam_id=exam_id,
                    document_id=doc_id,
                    chunk_index=0,
                    content="Art. 5o CF",
                    content_hash=hashlib.sha256(b"art5").hexdigest(),
                    token_count=8,
                    work_title="Prova 2025",
                    page_start=1,
                    page_end=1,
                )
                session.add(chunk)
                await session.flush()
                session.add(
                    ChunkTopic(
                        chunk_id=chunk.id,
                        topic_id=topic_id,
                        source=TopicLinkSource.MANUAL.value,
                    )
                )
                await session.commit()

            chunks_res = await client.get(f"/api/v1/exams/{exam_id}/documents/{doc_id}/chunks")
            assert chunks_res.status_code == 200
            assert chunks_res.json()["total"] == 1
            assert chunks_res.json()["items"][0]["topic_ids"] == [str(topic_id)]

            # Reprocess clears old chunks and enqueues a new ingest_past_exam job
            reproc_res = await client.post(f"/api/v1/exams/{exam_id}/documents/{doc_id}/reprocess")
            assert reproc_res.status_code == 202
            assert reproc_res.json()["job"]["job_type"] == "ingest_past_exam"

            chunks_after = await client.get(f"/api/v1/exams/{exam_id}/documents/{doc_id}/chunks")
            assert chunks_after.json()["total"] == 0

            # PATCH metadata
            patch_res = await client.patch(
                f"/api/v1/exams/{exam_id}/documents/{doc_id}",
                json={"work_title": "Prova Cebraspe 2025", "exam_year": 2025},
            )
            assert patch_res.status_code == 200
            assert patch_res.json()["work_title"] == "Prova Cebraspe 2025"

            # DELETE document removes BOTH primary PDF blob and CSV answer key blob!
            del_res = await client.delete(f"/api/v1/exams/{exam_id}/documents/{doc_id}")
            assert del_res.status_code == 204
            assert await storage.exists(exam_pdf_key) is False
            assert await storage.exists(key_csv_key) is False
    finally:
        await _cleanup(session_factory, exam_ids=exam_ids, stored_file_ids=[])
