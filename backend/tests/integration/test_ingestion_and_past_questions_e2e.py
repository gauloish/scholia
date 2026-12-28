from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from qdrant_client import QdrantClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.fakes.embeddings import FakeEmbeddingService
from tests.fakes.llm import FakeLLMGateway
from tests.fakes.storage import InMemoryStorageService

from scholia.ai.agents.past_question_extractor import (
    ExtractedOptionDraft,
    ExtractedPastQuestionDraft,
    ExtractedQuestionBatchOutput,
)
from scholia.ai.agents.syllabus_extractor import (
    SyllabusNodeDraft,
    SyllabusTreeOutput,
)
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.core.config import Settings
from scholia.db.base import JobStatus
from scholia.db.models.exam import Exam
from scholia.db.models.operations import Job, SystemEmbeddingConfig
from scholia.db.session import create_session_factory
from scholia.main import create_app
from scholia.modules.ingestion.parsers.hybrid_pdf_parser import HybridDocumentParser
from scholia.modules.jobs.runner import JobWorker
from scholia.worker import build_default_handlers


@pytest.mark.integration
async def test_all_three_ingestion_pipelines_and_past_question_curation_e2e(
    pg_engine: AsyncEngine,
) -> None:
    pg_database_url = pg_engine.url.render_as_string(hide_password=False)
    session_factory = create_session_factory(pg_engine)
    owner_id = uuid4()
    storage = InMemoryStorageService()
    vector_store = QdrantVectorStore(client=QdrantClient(":memory:"))
    embedder = FakeEmbeddingService(model_name="openai/text-embedding-3-small", dimensions=64)
    gateway = FakeLLMGateway()

    settings = Settings(
        app_env="test",
        database_url=pg_database_url,
        default_local_user_id=owner_id,
        embedding_model="openai/text-embedding-3-small",
        embedding_dimensions=64,
    )
    parser = HybridDocumentParser(settings=settings, storage=storage, llm_gateway=gateway)

    async with session_factory() as session:
        await session.execute(delete(SystemEmbeddingConfig))
        await session.commit()

    created_exam_ids: list[UUID] = []
    created_job_ids: list[UUID] = []

    try:
        app = create_app(
            settings,
            enable_db=True,
            storage_service=storage,
            vector_store=vector_store,
            embedding_service=embedder,
        )
        worker = JobWorker(
            settings=settings,
            session_factory=session_factory,
            handlers=build_default_handlers(
                vector_store=vector_store,
                embedding_service=embedder,
                storage=storage,
                parser=parser,
                llm_gateway=gateway,
            ),
        )

        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            # Create exam
            exam_res = await client.post(
                "/api/v1/exams",
                json={"name": "Concurso Auditoria E2E PR-10", "board": "FGV"},
            )
            assert exam_res.status_code == 201
            exam_id = UUID(exam_res.json()["id"])
            created_exam_ids.append(exam_id)

            # --------------------------------------------------------------
            # 1. Pipeline 1 — ingest_syllabus
            # --------------------------------------------------------------
            syllabus_md = (
                "# CONTEÚDO PROGRAMÁTICO\n"
                "1. Direito Administrativo\n"
                "1.1 Responsabilidade Civil Objetiva do Estado Art 37 § 6º\n"
                "2. Engenharia de Software\n"
                "2.1 Arquitetura Limpa e Protocolos\n"
            ).encode()

            gateway.enqueue_structured(
                SyllabusTreeOutput(
                    topics=[
                        SyllabusNodeDraft(
                            code="1",
                            title="Direito Administrativo",
                            children=[
                                SyllabusNodeDraft(
                                    code="1.1",
                                    title="Responsabilidade Civil Objetiva do Estado",
                                    description="Art. 37, § 6º da CF/88 e teoria do risco",
                                )
                            ],
                        ),
                        SyllabusNodeDraft(
                            code="2",
                            title="Engenharia de Software",
                            children=[
                                SyllabusNodeDraft(
                                    code="2.1",
                                    title="Arquitetura Limpa e Protocolos",
                                )
                            ],
                        ),
                    ]
                )
            )

            up_syl = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("edital.md", syllabus_md, "text/markdown")},
                data={"doc_type": "syllabus"},
            )
            assert up_syl.status_code == 202
            syl_doc_id = UUID(up_syl.json()["document"]["id"])
            syl_job_id = UUID(up_syl.json()["job"]["id"])
            created_job_ids.append(syl_job_id)

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            syl_job_res = await client.get(f"/api/v1/jobs/{syl_job_id}")
            assert syl_job_res.json()["status"] == JobStatus.READY.value
            assert syl_job_res.json()["result_json"]["topics_created"] == 4

            syl_doc_detail = await client.get(f"/api/v1/exams/{exam_id}/documents/{syl_doc_id}")
            assert syl_doc_detail.json()["status"] == "ready"

            tree_res = await client.get(f"/api/v1/exams/{exam_id}/syllabus")
            assert tree_res.status_code == 200
            tree = tree_res.json()
            assert len(tree) == 2
            resp_civil_topic_id = UUID(tree[0]["children"][0]["id"])

            syl_traces = await client.get(f"/api/v1/jobs/{syl_job_id}/traces")
            assert syl_traces.status_code == 200
            assert len(syl_traces.json()) == 1
            assert syl_traces.json()[0]["agent_role"] == "syllabus_extractor"

            # --------------------------------------------------------------
            # 2. Pipeline 2 — ingest_bibliography (with auto topic mapping!)
            # --------------------------------------------------------------
            bib_md = (
                "# Capitulo 1: Responsabilidade Civil do Estado\n\n"
                "## 1.1 Teoria do Risco Administrativo\n\n"
                "Direito Administrativo Responsabilidade Civil Objetiva do Estado "
                "Art. 37, § 6º da CF/88 e teoria do risco administrativo. "
                "As pessoas jurídicas de direito público respondem objetivamente "
                "pelos danos que seus agentes causarem a terceiros, assegurado o "
                "direito de regresso nos casos de dolo ou culpa.\n"
            ).encode()

            up_bib = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("manual_dir_adm.md", bib_md, "text/markdown")},
                data={
                    "doc_type": "bibliography",
                    "work_title": "Manual de Direito Administrativo",
                    "author": "Di Pietro",
                },
            )
            assert up_bib.status_code == 202
            bib_doc_id = UUID(up_bib.json()["document"]["id"])
            bib_job_id = UUID(up_bib.json()["job"]["id"])
            created_job_ids.append(bib_job_id)

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            bib_job_res = await client.get(f"/api/v1/jobs/{bib_job_id}")
            assert bib_job_res.json()["status"] == JobStatus.READY.value
            assert bib_job_res.json()["result_json"]["chunks_created"] >= 1
            assert bib_job_res.json()["result_json"]["topic_links_created"] >= 1

            chunks_res = await client.get(f"/api/v1/exams/{exam_id}/documents/{bib_doc_id}/chunks")
            assert chunks_res.status_code == 200
            chunks_items = chunks_res.json()["items"]
            assert len(chunks_items) >= 1
            assert chunks_items[0]["chapter"] == "Capitulo 1: Responsabilidade Civil do Estado"
            assert str(resp_civil_topic_id) in chunks_items[0]["topic_ids"]

            # Syllabus coverage metrics now reflect indexed bibliography chunks!
            tree_after_bib = (await client.get(f"/api/v1/exams/{exam_id}/syllabus")).json()
            assert tree_after_bib[0]["children"][0]["direct_chunk_count"] >= 1
            assert tree_after_bib[0]["total_chunk_count"] >= 1

            # --------------------------------------------------------------
            # 3. Pipeline 3 — ingest_past_exam (with separate CSV answer key)
            # --------------------------------------------------------------
            past_exam_md = (
                "Texto para as questões 1 a 2:\n"
                "Um servidor público causou dano material a cidadão no exercício da função.\n\n"
                "QUESTÃO 1\n"
                "À luz do Art. 37, § 6º da CF/88, a responsabilidade do Estado é:\n"
                "A) Objetiva na modalidade risco administrativo.\n"
                "B) Sempre subjetiva.\n\n"
                "QUESTÃO 2\n"
                "Observe o gráfico abaixo sobre o dano estatal e assinale a alternativa:\n"
                "A) Opção A.\n"
                "B) Opção B.\n"
            ).encode()
            answer_key_csv = b"1,A\n2,X\n"

            gateway.enqueue_structured(
                ExtractedQuestionBatchOutput(
                    questions=[
                        ExtractedPastQuestionDraft(
                            question_number="1",
                            question_type="multiple_choice",
                            stem=(
                                "Um servidor público causou dano material no exercício da função. "
                                "À luz do Art. 37, § 6º da CF/88, a responsabilidade civil "
                                "objetiva do Estado é:"
                            ),
                            options=[
                                ExtractedOptionDraft(
                                    label="A", text="Objetiva na modalidade risco administrativo."
                                ),
                                ExtractedOptionDraft(label="B", text="Sempre subjetiva."),
                            ],
                            correct_answer="B",  # Deliberately wrong: official CSV ("A") must win!
                            has_visual_dependency=False,
                            page_number=1,
                        ),
                        ExtractedPastQuestionDraft(
                            question_number="2",
                            question_type="multiple_choice",
                            stem="Observe o gráfico abaixo sobre o dano estatal e assinale:",
                            options=[
                                ExtractedOptionDraft(label="A", text="Opção A."),
                                ExtractedOptionDraft(label="B", text="Opção B."),
                            ],
                            correct_answer="A",  # Official CSV marks X -> must become None!
                            has_visual_dependency=True,
                            page_number=1,
                        ),
                    ]
                )
            )

            up_pq = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={
                    "file": ("prova_fgv_2025.md", past_exam_md, "text/markdown"),
                    "answer_key_file": ("gabarito.csv", answer_key_csv, "text/csv"),
                },
                data={
                    "doc_type": "past_exam",
                    "board": "FGV",
                    "exam_year": "2025",
                    "topic_ids": str(resp_civil_topic_id),
                },
            )
            assert up_pq.status_code == 202
            pq_job_id = UUID(up_pq.json()["job"]["id"])
            created_job_ids.append(pq_job_id)

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            pq_job_res = await client.get(f"/api/v1/jobs/{pq_job_id}")
            assert pq_job_res.json()["status"] == JobStatus.READY.value
            assert pq_job_res.json()["result_json"]["questions_created"] == 2
            assert pq_job_res.json()["result_json"]["answer_key_entries"] == 2

            # --------------------------------------------------------------
            # 4. Past Questions Curation API (RF-07) + Immediate Qdrant Sync
            # --------------------------------------------------------------
            list_pq = await client.get(
                f"/api/v1/exams/{exam_id}/past-questions",
                params={
                    "board": "fgv",
                    "exam_year": 2025,
                    "topic_id": str(resp_civil_topic_id),
                },
            )
            assert list_pq.status_code == 200
            items = list_pq.json()["items"]
            assert len(items) == 2
            q1 = next(i for i in items if i["question_number"] == "1")
            q2 = next(i for i in items if i["question_number"] == "2")
            assert q1["correct_answer"] == "A"  # Official CSV overrode LLM
            assert q2["correct_answer"] is None  # Annulled X normalized to None
            assert q2["has_visual_dependency"] is True

            # Search filter `q`
            q_search = await client.get(
                f"/api/v1/exams/{exam_id}/past-questions",
                params={"q": "risco", "has_visual_dependency": False},
            )
            assert q_search.status_code == 200

            # HybridRetriever returns ONLY q1 (q2 is visual + annulled)
            retriever = HybridRetriever(vector_store=vector_store, embedding_service=embedder)
            usage = UsageContext(
                owner_id=owner_id,
                exam_id=exam_id,
                job_id=None,
                agent_role="retriever",
            )
            few_shot_before = await retriever.search_past_questions(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37 § 6º responsabilidade civil objetiva",
                context=usage,
                topic_ids=[resp_civil_topic_id],
            )
            assert [p.point_id for p in few_shot_before] == [UUID(q1["id"])]

            # Deactivating q1 via PATCH immediately excludes it from Qdrant retrieval!
            patch_off = await client.patch(
                f"/api/v1/exams/{exam_id}/past-questions/{q1['id']}",
                json={"is_active": False},
            )
            assert patch_off.status_code == 200
            assert patch_off.json()["is_active"] is False

            few_shot_after_off = await retriever.search_past_questions(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37 § 6º responsabilidade civil objetiva",
                context=usage,
                topic_ids=[resp_civil_topic_id],
            )
            assert few_shot_after_off == []

            # Re-activating + editing stem re-embeds & restores it in Qdrant
            patch_on = await client.patch(
                f"/api/v1/exams/{exam_id}/past-questions/{q1['id']}",
                json={
                    "is_active": True,
                    "stem": (
                        "Questão revisada sobre Art. 37, § 6º da CF/88 e responsabilidade "
                        "civil objetiva do Estado brasileiro."
                    ),
                },
            )
            assert patch_on.status_code == 200
            few_shot_restored = await retriever.search_past_questions(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37 § 6º responsabilidade civil objetiva",
                context=usage,
                topic_ids=[resp_civil_topic_id],
            )
            assert [p.point_id for p in few_shot_restored] == [UUID(q1["id"])]

            # Deleting q1 removes it from both PostgreSQL and Qdrant
            del_q1 = await client.delete(f"/api/v1/exams/{exam_id}/past-questions/{q1['id']}")
            assert del_q1.status_code == 204
            few_shot_deleted = await retriever.search_past_questions(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37 § 6º responsabilidade civil objetiva",
                context=usage,
                topic_ids=[resp_civil_topic_id],
            )
            assert few_shot_deleted == []
    finally:
        async with session_factory() as session:
            if created_job_ids:
                await session.execute(delete(Job).where(Job.id.in_(created_job_ids)))
            if created_exam_ids:
                await session.execute(delete(Exam).where(Exam.id.in_(created_exam_ids)))
            await session.execute(delete(SystemEmbeddingConfig))
            await session.commit()
