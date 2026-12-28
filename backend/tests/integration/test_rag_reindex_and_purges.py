from __future__ import annotations

import hashlib
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from qdrant_client import QdrantClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.fakes.embeddings import FakeEmbeddingService
from tests.fakes.storage import InMemoryStorageService

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.retrieval.protocol import HybridSearchQuery
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.core.config import Settings
from scholia.db.base import JobStatus, JobType
from scholia.db.models.document import (
    ChunkTopic,
    DocumentChunk,
    PastQuestion,
    PastQuestionTopic,
)
from scholia.db.models.exam import Exam
from scholia.db.models.operations import Job, SystemEmbeddingConfig
from scholia.db.session import create_session_factory
from scholia.main import create_app
from scholia.modules.jobs.runner import JobWorker
from scholia.worker import build_default_handlers

VALID_PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
SECOND_PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /Second true >>\nendobj\n%%EOF\n"


@pytest.mark.integration
async def test_embedding_guard_mismatch_reindex_and_domain_vector_purges(
    pg_engine: AsyncEngine,
) -> None:
    pg_database_url = pg_engine.url.render_as_string(hide_password=False)
    session_factory = create_session_factory(pg_engine)
    owner_id = uuid4()
    storage = InMemoryStorageService()
    qdrant_client = QdrantClient(":memory:")
    vector_store = QdrantVectorStore(client=qdrant_client)
    embedder_v1 = FakeEmbeddingService(model_name="openai/text-embedding-3-small", dimensions=64)

    settings_v1 = Settings(
        app_env="test",
        database_url=pg_database_url,
        default_local_user_id=owner_id,
        embedding_model="openai/text-embedding-3-small",
        embedding_dimensions=64,
        embedding_batch_size=2,
    )
    settings_v2 = Settings(
        app_env="test",
        database_url=pg_database_url,
        default_local_user_id=owner_id,
        embedding_model="gemini/gemini-embedding-001",
        embedding_dimensions=128,
        embedding_batch_size=2,
    )

    # Ensure clean singleton config state prior to test
    async with session_factory() as session:
        await session.execute(delete(SystemEmbeddingConfig))
        await session.commit()

    created_exam_ids: list[UUID] = []
    created_job_ids: list[UUID] = []

    try:
        # ------------------------------------------------------------------
        # 1. Boot v1 -> initializes system_embedding_config & healthy checks
        # ------------------------------------------------------------------
        app_v1 = create_app(
            settings_v1,
            enable_db=True,
            storage_service=storage,
            vector_store=vector_store,
            embedding_service=embedder_v1,
        )
        async with (
            app_v1.router.lifespan_context(app_v1),
            AsyncClient(
                transport=ASGITransport(app=app_v1),
                base_url="http://testserver",
            ) as client_v1,
        ):
            health = await client_v1.get("/api/v1/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            assert health.json()["checks"] == {
                "database": "ok",
                "qdrant": "ok",
                "embedding_config": "ok",
            }

            # Create exam + 2-level syllabus subtree (auto-indexed into Qdrant!)
            exam_res = await client_v1.post(
                "/api/v1/exams",
                json={"name": "Concurso Magistratura RAG"},
            )
            assert exam_res.status_code == 201
            exam_id = UUID(exam_res.json()["id"])
            created_exam_ids.append(exam_id)

            parent_res = await client_v1.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"code": "1", "title": "Direito Constitucional"},
            )
            assert parent_res.status_code == 201
            parent_topic_id = UUID(parent_res.json()["id"])

            child_res = await client_v1.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={
                    "parent_id": str(parent_topic_id),
                    "code": "1.1",
                    "title": "Art. 37 Responsabilidade Civil",
                },
            )
            assert child_res.status_code == 201
            child_topic_id = UUID(child_res.json()["id"])

            # Upload bibliography document
            up_res = await client_v1.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("constitucional.pdf", VALID_PDF_BYTES, "application/pdf")},
                data={
                    "doc_type": "bibliography",
                    "work_title": "Curso de Direito Constitucional",
                },
            )
            assert up_res.status_code == 202
            doc_id = UUID(up_res.json()["document"]["id"])
            created_job_ids.append(UUID(up_res.json()["job"]["id"]))

            # Seed 1 document_chunk and 1 past_question directly in PostgreSQL
            chunk_id = uuid4()
            pq_id = uuid4()
            async with session_factory() as session:
                session.add(
                    DocumentChunk(
                        id=chunk_id,
                        exam_id=exam_id,
                        document_id=doc_id,
                        chunk_index=0,
                        content=(
                            "O Art. 37, § 6º da Constituição estabelece responsabilidade "
                            "civil objetiva das pessoas jurídicas de direito público."
                        ),
                        content_hash=hashlib.sha256(b"chunk-art-37").hexdigest(),
                        token_count=20,
                        work_title="Curso de Direito Constitucional",
                        page_start=12,
                        page_end=12,
                        is_active=True,
                    )
                )
                session.add(
                    PastQuestion(
                        id=pq_id,
                        exam_id=exam_id,
                        document_id=doc_id,
                        question_number="1",
                        question_type="multiple_choice",
                        stem="Sobre o Art. 37, § 6º da CF/88, assinale a correta:",
                        options_json=[
                            {"label": "A", "text": "Responsabilidade objetiva do Estado."},
                            {"label": "B", "text": "Responsabilidade sempre subjetiva."},
                        ],
                        correct_answer="A",
                        board="FGV",
                        exam_year=2025,
                        page_number=1,
                        has_visual_dependency=False,
                        is_active=True,
                    )
                )
                await session.flush()
                session.add(
                    ChunkTopic(
                        chunk_id=chunk_id,
                        topic_id=child_topic_id,
                        source="manual",
                    )
                )
                session.add(
                    PastQuestionTopic(
                        past_question_id=pq_id,
                        topic_id=child_topic_id,
                        source="manual",
                    )
                )
                await session.commit()

        # ------------------------------------------------------------------
        # 2. Boot v2 (new model/dim) -> mismatch detected & ingestion blocked
        # ------------------------------------------------------------------
        embedder_v2 = FakeEmbeddingService(
            model_name="gemini/gemini-embedding-001",
            dimensions=128,
        )
        app_v2 = create_app(
            settings_v2,
            enable_db=True,
            storage_service=storage,
            vector_store=vector_store,
            embedding_service=embedder_v2,
        )
        async with (
            app_v2.router.lifespan_context(app_v2),
            AsyncClient(
                transport=ASGITransport(app=app_v2),
                base_url="http://testserver",
            ) as client_v2,
        ):
            health_v2 = await client_v2.get("/api/v1/health")
            assert health_v2.status_code == 200
            assert health_v2.json()["status"] == "degraded"
            assert health_v2.json()["checks"]["embedding_config"] == ("embedding_config_mismatch")

            # New upload blocked with 503 embedding_config_mismatch
            blocked_upload = await client_v2.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("second.pdf", SECOND_PDF_BYTES, "application/pdf")},
                data={"doc_type": "bibliography"},
            )
            assert blocked_upload.status_code == 503
            assert blocked_upload.json()["error_code"] == "embedding_config_mismatch"
            assert (
                blocked_upload.json()["meta"]["action_required"]
                == "POST /api/v1/system/reindex-embeddings"
            )

            # Reprocess also blocked with 503
            blocked_reprocess = await client_v2.post(
                f"/api/v1/exams/{exam_id}/documents/{doc_id}/reprocess"
            )
            assert blocked_reprocess.status_code == 503
            assert blocked_reprocess.json()["error_code"] == "embedding_config_mismatch"

            # Enqueue reindex_embeddings via POST /api/v1/system/reindex-embeddings
            reindex_res = await client_v2.post("/api/v1/system/reindex-embeddings")
            assert reindex_res.status_code == 202
            reindex_job_id = UUID(reindex_res.json()["id"])
            created_job_ids.append(reindex_job_id)
            assert reindex_res.json()["job_type"] == JobType.REINDEX_EMBEDDINGS.value

            # Run JobWorker to execute reindex_embeddings end-to-end
            worker = JobWorker(
                settings=settings_v2,
                session_factory=session_factory,
                handlers=build_default_handlers(
                    vector_store=vector_store,
                    embedding_service=embedder_v2,
                ),
            )
            # Claim all pending jobs (skip earlier ingest_bibliography with no handler
            # by only running after marking it cancelled, or cancelling it first).
            async with session_factory() as session:
                ingest_job = await session.get(Job, created_job_ids[0])
                assert ingest_job is not None
                ingest_job.status = JobStatus.CANCELLED.value
                await session.commit()

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            async with session_factory() as session:
                done_job = await session.get(Job, reindex_job_id)
                assert done_job is not None
                assert done_job.status == JobStatus.READY.value
                assert done_job.result_json is not None
                assert done_job.result_json["embedding_dimensions"] == 128
                assert done_job.result_json["syllabus_topics_indexed"] == 2
                assert done_job.result_json["document_chunks_indexed"] == 1
                assert done_job.result_json["past_questions_indexed"] == 1

                cfg_row = await session.scalar(
                    select(SystemEmbeddingConfig).where(SystemEmbeddingConfig.id == 1)
                )
                assert cfg_row is not None
                assert cfg_row.embedding_model == "gemini/gemini-embedding-001"
                assert cfg_row.embedding_dimensions == 128

            # Health is restored to ok!
            health_ok = await client_v2.get("/api/v1/health")
            assert health_ok.json()["status"] == "ok"
            assert health_ok.json()["checks"]["embedding_config"] == "ok"

            # HybridRetriever finds reindexed chunk and past question under dim=48
            retriever = HybridRetriever(
                vector_store=vector_store,
                embedding_service=embedder_v2,
            )
            ctx = UsageContext(
                owner_id=owner_id,
                exam_id=exam_id,
                job_id=None,
                agent_role="retriever",
            )
            bib_hits = await retriever.search_bibliography(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37, § 6º responsabilidade civil objetiva",
                context=ctx,
                topic_ids=[child_topic_id],
            )
            assert [h.point_id for h in bib_hits] == [chunk_id]

            pq_hits = await retriever.search_past_questions(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37, § 6º",
                context=ctx,
                topic_ids=[child_topic_id],
            )
            assert [h.point_id for h in pq_hits] == [pq_id]

            # ----------------------------------------------------------
            # 3. Domain updates & deletes propagate to Qdrant
            # ----------------------------------------------------------
            patch_doc = await client_v2.patch(
                f"/api/v1/exams/{exam_id}/documents/{doc_id}",
                json={"work_title": "Direito Constitucional Revisto"},
            )
            assert patch_doc.status_code == 200
            updated_hits = await retriever.search_bibliography(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37",
                context=ctx,
            )
            assert updated_hits[0].payload["work_title"] == "Direito Constitucional Revisto"

            # Deleting parent syllabus topic purges both parent + child from Qdrant
            del_topic = await client_v2.delete(
                f"/api/v1/exams/{exam_id}/syllabus/topics/{parent_topic_id}"
            )
            assert del_topic.status_code == 204
            syllabus_hits = await retriever.search_syllabus_topics(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Direito Constitucional Art. 37",
                context=ctx,
            )
            assert syllabus_hits == []

            # Deleting document purges its chunk & past question from Qdrant
            del_doc = await client_v2.delete(f"/api/v1/exams/{exam_id}/documents/{doc_id}")
            assert del_doc.status_code == 204
            after_doc_delete = await vector_store.hybrid_search(
                HybridSearchQuery(
                    owner_id=owner_id,
                    exam_id=exam_id,
                    doc_type="bibliography",
                    dense_vector=await embedder_v2.embed_query("Art. 37", context=ctx),
                    sparse_vector=retriever._sparse_encoder.encode_query("Art. 37"),
                    only_active=False,
                )
            )
            assert after_doc_delete == []

            # New upload succeeds now that config is aligned, and delete_exam cleans up
            ok_upload = await client_v2.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("second.pdf", SECOND_PDF_BYTES, "application/pdf")},
                data={"doc_type": "bibliography"},
            )
            assert ok_upload.status_code == 202
            created_job_ids.append(UUID(ok_upload.json()["job"]["id"]))

            del_exam = await client_v2.delete(f"/api/v1/exams/{exam_id}")
            assert del_exam.status_code == 204
            created_exam_ids.remove(exam_id)
    finally:
        async with session_factory() as session:
            if created_job_ids:
                await session.execute(delete(Job).where(Job.id.in_(created_job_ids)))
            if created_exam_ids:
                await session.execute(delete(Exam).where(Exam.id.in_(created_exam_ids)))
            await session.execute(delete(SystemEmbeddingConfig))
            await session.commit()
