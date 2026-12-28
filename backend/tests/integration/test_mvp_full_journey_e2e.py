"""End-to-end MVP acceptance test covering the complete RF-01 -> RF-15 user journey.

Validates every functional requirement and core non-functional invariant (RNF-02, RNF-05,
RNF-08, RNF-09, RNF-11) against a real PostgreSQL 17 instance with $0 LLM cost:
Exam CRUD -> Syllabus ingestion & manual editing -> Bibliography 2-level deduplication &
chunk indexing -> Past exam ingestion with separate answer key & curation -> Pre-validation
422 -> Agentic generation with critic refinement & verifiable scholia -> Player autosave &
immutable submission -> Detailed review -> Hierarchical topic analytics rollup -> LLM usage
analytics -> Job execution traces -> Exam deletion with Qdrant purge & shared blob GC.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from qdrant_client import QdrantClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.fakes.embeddings import FakeEmbeddingService
from tests.fakes.llm import FakeLLMGateway
from tests.fakes.storage import InMemoryStorageService

from scholia.ai.agents.critic import CriticIssue, CriticVerdict
from scholia.ai.agents.generator import (
    CitationDraft,
    GeneratedOptionDraft,
    GeneratedQuestionDraft,
)
from scholia.ai.agents.past_question_extractor import (
    ExtractedOptionDraft,
    ExtractedPastQuestionDraft,
    ExtractedQuestionBatchOutput,
)
from scholia.ai.agents.syllabus_extractor import SyllabusNodeDraft, SyllabusTreeOutput
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.core.config import Settings
from scholia.db.base import JobStatus, utc_now
from scholia.db.models.document import Document, StoredFile
from scholia.db.models.exam import Exam
from scholia.db.models.operations import Job, LLMUsageLog, SystemEmbeddingConfig
from scholia.db.session import create_session_factory
from scholia.main import create_app
from scholia.modules.ingestion.parsers.hybrid_pdf_parser import HybridDocumentParser
from scholia.modules.jobs.runner import JobWorker
from scholia.worker import build_default_handlers


@pytest.mark.integration
async def test_mvp_full_journey_rf01_through_rf15_and_gc_e2e(
    pg_engine: AsyncEngine,
) -> None:
    """Exercise the entire Scholia MVP lifecycle from RF-01 through RF-15 and cleanup GC."""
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
        max_daily_cost_usd=Decimal("10.00"),
        max_cost_usd_per_job=Decimal("2.00"),
    )
    parser = HybridDocumentParser(settings=settings, storage=storage, llm_gateway=gateway)

    async with session_factory() as session:
        await session.execute(delete(SystemEmbeddingConfig))
        await session.commit()

    created_exam_ids: list[UUID] = []
    created_job_ids: list[UUID] = []
    created_usage_ids: list[UUID] = []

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
            # ------------------------------------------------------------------
            # Health check confirms DB, Qdrant, and embedding_config alignment
            # ------------------------------------------------------------------
            health_res = await client.get("/api/v1/health")
            assert health_res.status_code == 200
            health_body = health_res.json()
            assert health_body["status"] == "ok"
            assert health_body["checks"]["database"] == "ok"
            assert health_body["checks"]["qdrant"] == "ok"
            assert health_body["checks"]["embedding_config"] == "ok"

            # ------------------------------------------------------------------
            # RF-01: Exam CRUD (primary exam + secondary exam for 2-level dedup)
            # ------------------------------------------------------------------
            exam_res = await client.post(
                "/api/v1/exams",
                json={
                    "name": "Concurso Auditor Federal — MVP E2E",
                    "description": "Jornada completa RF-01 a RF-15",
                    "institution": "Tribunal de Contas",
                    "board": "FGV",
                    "target_year": 2026,
                    "language": "pt-BR",
                    "default_question_format": "multiple_choice",
                    "options_count": 4,
                    "wrong_answer_penalty": "0.00",
                    "allow_blank": True,
                },
            )
            assert exam_res.status_code == 201
            exam_id = UUID(exam_res.json()["id"])
            created_exam_ids.append(exam_id)

            patch_exam = await client.patch(
                f"/api/v1/exams/{exam_id}",
                json={"description": "Jornada completa RF-01 a RF-15 (atualizada)"},
            )
            assert patch_exam.status_code == 200
            assert "atualizada" in patch_exam.json()["description"]

            exam2_res = await client.post(
                "/api/v1/exams",
                json={"name": "Exame Secundário Deduplicação", "board": "FGV"},
            )
            assert exam2_res.status_code == 201
            exam2_id = UUID(exam2_res.json()["id"])
            created_exam_ids.append(exam2_id)

            exams_list = await client.get("/api/v1/exams")
            assert exams_list.status_code == 200
            listed_ids = {item["id"] for item in exams_list.json()["items"]}
            assert {str(exam_id), str(exam2_id)}.issubset(listed_ids)

            # ------------------------------------------------------------------
            # RF-02: Syllabus Ingestion (async job + AI extraction + Qdrant)
            # ------------------------------------------------------------------
            syllabus_md = (
                "# CONTEÚDO PROGRAMÁTICO\n"
                "1. Direito Administrativo\n"
                "1.1 Responsabilidade Civil Objetiva do Estado (Art. 37, § 6º)\n"
                "1.2 Atos Administrativos e Autotutela\n"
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
                                    title="Responsabilidade Civil do Estado",
                                    description="Art. 37, § 6º da CF/88 e teoria do risco",
                                ),
                                SyllabusNodeDraft(
                                    code="1.2",
                                    title="Atos Administrativos e Autotutela",
                                    description="Anulação ex tunc e revogação ex nunc",
                                ),
                            ],
                        )
                    ]
                )
            )

            up_syl = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("edital_2026.md", syllabus_md, "text/markdown")},
                data={"doc_type": "syllabus"},
            )
            assert up_syl.status_code == 202
            syl_job_id = UUID(up_syl.json()["job"]["id"])
            created_job_ids.append(syl_job_id)

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            syl_job = (await client.get(f"/api/v1/jobs/{syl_job_id}")).json()
            assert syl_job["status"] == JobStatus.READY.value
            assert syl_job["result_json"]["topics_created"] == 3

            # ------------------------------------------------------------------
            # RF-03: Manual Syllabus Tree Editing (rename + create uncovered node)
            # ------------------------------------------------------------------
            tree = (await client.get(f"/api/v1/exams/{exam_id}/syllabus")).json()
            assert len(tree) == 1
            parent_topic_id = UUID(tree[0]["id"])
            resp_topic_id = UUID(tree[0]["children"][0]["id"])
            atos_topic_id = UUID(tree[0]["children"][1]["id"])

            rename_res = await client.patch(
                f"/api/v1/exams/{exam_id}/syllabus/topics/{resp_topic_id}",
                json={"title": "Responsabilidade Civil Objetiva do Estado (Art. 37, § 6º)"},
            )
            assert rename_res.status_code == 200

            uncovered_res = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"code": "2", "title": "Direito Financeiro (Sem Bibliografia)"},
            )
            assert uncovered_res.status_code == 201
            uncovered_topic_id = UUID(uncovered_res.json()["id"])

            reorder_res = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/reorder",
                json={
                    "items": [
                        {
                            "topic_id": str(atos_topic_id),
                            "parent_id": str(parent_topic_id),
                            "order_index": 0,
                        },
                        {
                            "topic_id": str(resp_topic_id),
                            "parent_id": str(parent_topic_id),
                            "order_index": 1,
                        },
                    ]
                },
            )
            assert reorder_res.status_code == 200

            # ------------------------------------------------------------------
            # RF-04 & RF-05: Bibliography Ingestion + 2-Level Deduplication
            # ------------------------------------------------------------------
            bib_bytes = (
                "# Capítulo 1 — Responsabilidade Civil do Estado\n\n"
                "## 1.1 Teoria do Risco Administrativo\n\n"
                "O Art. 37, § 6º da Constituição Federal determina que as pessoas jurídicas "
                "de direito público e as de direito privado prestadoras de serviços públicos "
                "responderão objetivamente pelos danos que seus agentes causarem a terceiros, "
                "assegurado o direito de regresso contra o responsável nos casos de dolo ou "
                "culpa. A culpa exclusiva da vítima rompe o nexo causal e exclui a "
                "responsabilidade estatal.\n"
            ).encode()

            up_bib1 = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("manual_dir_adm.md", bib_bytes, "text/markdown")},
                data={
                    "doc_type": "bibliography",
                    "work_title": "Manual de Direito Administrativo",
                    "author": "Autor Sintético",
                    "topic_ids": [str(resp_topic_id)],
                },
            )
            assert up_bib1.status_code == 202
            bib1_doc = up_bib1.json()["document"]
            bib1_doc_id = UUID(bib1_doc["id"])
            bib1_sha256: str = bib1_doc["sha256"]
            bib1_job_id = UUID(up_bib1.json()["job"]["id"])
            created_job_ids.append(bib1_job_id)

            async with session_factory() as session:
                sf1 = await session.scalar(
                    select(StoredFile).where(StoredFile.sha256 == bib1_sha256)
                )
                assert sf1 is not None
                bib1_storage_key = sf1.storage_key
                bib1_stored_file_id = sf1.id

            # Same file in the same exam -> 409 Conflict (level-1 dedup)
            dup_same_exam = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("manual_copia.md", bib_bytes, "text/markdown")},
                data={"doc_type": "bibliography"},
            )
            assert dup_same_exam.status_code == 409
            assert dup_same_exam.json()["error_code"] == "duplicate_document_in_exam"

            # Same file in a different exam -> 202 Accepted reusing same CAS blob (level-2 dedup)
            up_bib2 = await client.post(
                f"/api/v1/exams/{exam2_id}/documents",
                files={"file": ("manual_exame2.md", bib_bytes, "text/markdown")},
                data={"doc_type": "bibliography", "work_title": "Manual Compartilhado"},
            )
            assert up_bib2.status_code == 202
            bib2_doc_id = UUID(up_bib2.json()["document"]["id"])
            assert up_bib2.json()["document"]["sha256"] == bib1_sha256
            async with session_factory() as session:
                doc2_row = await session.get(Document, bib2_doc_id)
                assert doc2_row is not None
                assert doc2_row.stored_file_id == bib1_stored_file_id
            bib2_job_id = UUID(up_bib2.json()["job"]["id"])
            created_job_ids.append(bib2_job_id)

            # Run both bibliography ingestion jobs
            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()
            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            chunks_res = await client.get(f"/api/v1/exams/{exam_id}/documents/{bib1_doc_id}/chunks")
            assert chunks_res.status_code == 200
            chunks = chunks_res.json()["items"]
            assert len(chunks) >= 1
            chunk_id = UUID(chunks[0]["id"])
            assert chunks[0]["chapter"] == "Capítulo 1 — Responsabilidade Civil do Estado"
            assert chunks[0]["work_title"] == "Manual de Direito Administrativo"
            assert str(resp_topic_id) in chunks[0]["topic_ids"]

            # ------------------------------------------------------------------
            # RF-06 & RF-07: Past Exam with Separate Answer Key + Curation
            # ------------------------------------------------------------------
            past_exam_bytes = (
                "QUESTÃO 1\n"
                "À luz do Art. 37, § 6º da CF/88, assinale a alternativa correta sobre a "
                "responsabilidade civil do Estado:\n"
                "A) É objetiva sob a teoria do risco administrativo.\n"
                "B) Exige prova de dolo do agente público pelo lesado.\n"
                "C) Adota a teoria do risco integral sem excludentes.\n"
                "D) A ação regressiva dispensa culpa do agente.\n"
            ).encode()
            answer_key_csv = b"1,A\n"

            gateway.enqueue_structured(
                ExtractedQuestionBatchOutput(
                    questions=[
                        ExtractedPastQuestionDraft(
                            question_number="1",
                            question_type="multiple_choice",
                            stem=(
                                "À luz do Art. 37, § 6º da CF/88, assinale a alternativa correta "
                                "sobre a responsabilidade civil do Estado:"
                            ),
                            options=[
                                ExtractedOptionDraft(
                                    label="A",
                                    text="É objetiva sob a teoria do risco administrativo.",
                                ),
                                ExtractedOptionDraft(
                                    label="B",
                                    text="Exige prova de dolo do agente público pelo lesado.",
                                ),
                                ExtractedOptionDraft(
                                    label="C",
                                    text="Adota a teoria do risco integral sem excludentes.",
                                ),
                                ExtractedOptionDraft(
                                    label="D",
                                    text="A ação regressiva dispensa culpa do agente.",
                                ),
                            ],
                            correct_answer="B",  # Official CSV ("A") must take precedence
                            has_visual_dependency=False,
                            page_number=1,
                        )
                    ]
                )
            )

            up_pq = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={
                    "file": ("prova_fgv_2025.md", past_exam_bytes, "text/markdown"),
                    "answer_key_file": ("gabarito_fgv.csv", answer_key_csv, "text/csv"),
                },
                data={
                    "doc_type": "past_exam",
                    "board": "FGV",
                    "exam_year": "2025",
                    "topic_ids": [str(resp_topic_id)],
                },
            )
            assert up_pq.status_code == 202
            pq_job_id = UUID(up_pq.json()["job"]["id"])
            created_job_ids.append(pq_job_id)

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            pq_list = (
                await client.get(
                    f"/api/v1/exams/{exam_id}/past-questions",
                    params={"board": "FGV", "exam_year": 2025},
                )
            ).json()["items"]
            assert len(pq_list) == 1
            pq_id = pq_list[0]["id"]
            assert pq_list[0]["correct_answer"] == "A"

            # Curation toggle off -> excluded from few-shot retrieval -> toggle back on
            retriever = HybridRetriever(vector_store=vector_store, embedding_service=embedder)
            usage_ctx = UsageContext(
                owner_id=owner_id,
                exam_id=exam_id,
                job_id=None,
                agent_role="retriever",
            )
            assert (
                await client.patch(
                    f"/api/v1/exams/{exam_id}/past-questions/{pq_id}",
                    json={"is_active": False},
                )
            ).status_code == 200
            assert (
                await retriever.search_past_questions(
                    owner_id=owner_id,
                    exam_id=exam_id,
                    query_text="Art. 37 § 6º responsabilidade civil objetiva",
                    context=usage_ctx,
                    topic_ids=[resp_topic_id],
                )
                == []
            )
            assert (
                await client.patch(
                    f"/api/v1/exams/{exam_id}/past-questions/{pq_id}",
                    json={"is_active": True},
                )
            ).status_code == 200

            # ------------------------------------------------------------------
            # RF-09: Pre-validation blocks uncovered topic with 422
            # ------------------------------------------------------------------
            blocked_sim = await client.post(
                f"/api/v1/exams/{exam_id}/simulations",
                json={
                    "title": "Simulado Sem Lastro",
                    "topic_ids": [str(uncovered_topic_id)],
                    "question_count": 2,
                },
            )
            assert blocked_sim.status_code == 422
            assert blocked_sim.json()["error_code"] == "insufficient_bibliography"
            assert blocked_sim.json()["meta"]["uncovered_topic_ids"] == [str(uncovered_topic_id)]

            # ------------------------------------------------------------------
            # RF-10 & RF-08: Agentic Generation (1 Critic Rejection + Refinement)
            # ------------------------------------------------------------------
            excerpt = (
                "pessoas jurídicas de direito público e as de direito privado prestadoras "
                "de serviços públicos responderão objetivamente pelos danos"
            )
            # Q1: Rejected on round 0 by critic, then approved on round 1!
            q1_draft = GeneratedQuestionDraft(
                question_type="multiple_choice",
                difficulty="medium",
                stem=(
                    "Sobre a responsabilidade civil do Estado prevista no Art. 37, § 6º da "
                    "Constituição Federal, assinale a alternativa correta:"
                ),
                options=[
                    GeneratedOptionDraft(
                        label="A",
                        text=(
                            "É objetiva sob a teoria do risco administrativo, "
                            "admitindo excludentes."
                        ),
                        explanation=(
                            "Correta conforme o Art. 37, § 6º e a teoria do risco administrativo."
                        ),
                    ),
                    GeneratedOptionDraft(
                        label="B",
                        text="Exige comprovação de culpa do agente público pelo terceiro lesado.",
                        explanation=(
                            "Incorreta, pois a responsabilidade estatal é objetiva "
                            "perante terceiros."
                        ),
                    ),
                    GeneratedOptionDraft(
                        label="C",
                        text="Não admite exclusão em hipótese de culpa exclusiva da vítima.",
                        explanation=(
                            "Incorreta, pois a culpa exclusiva da vítima rompe o nexo causal."
                        ),
                    ),
                    GeneratedOptionDraft(
                        label="D",
                        text="A ação regressiva independe de dolo ou culpa do servidor.",
                        explanation="Incorreta, pois o direito de regresso exige dolo ou culpa.",
                    ),
                ],
                correct_answer="A",
                general_scholium=(
                    "O Art. 37, § 6º da CF/88 consagra a responsabilidade objetiva sob a teoria "
                    "do risco administrativo, admitindo culpa exclusiva da vítima como excludente."
                ),
                citations=[
                    CitationDraft(
                        chunk_id=chunk_id,
                        option_label="GENERAL",
                        quoted_excerpt=excerpt,
                    )
                ],
            )
            gateway.enqueue_structured(q1_draft)
            gateway.enqueue_structured(
                CriticVerdict(
                    syllabus_alignment_ok=True,
                    single_unambiguous_answer_ok=True,
                    scholia_faithfulness_ok=False,
                    language_and_style_ok=True,
                    approved=False,
                    issues=[
                        CriticIssue(
                            severity="blocking",
                            field="scholium",
                            reason=(
                                "Reforce explicitamente o papel do direito de regresso subjetivo."
                            ),
                            fix_instruction="Inclua a exigência de dolo ou culpa no regresso.",
                        )
                    ],
                )
            )
            gateway.enqueue_structured(q1_draft)
            gateway.enqueue_structured(
                CriticVerdict(
                    syllabus_alignment_ok=True,
                    single_unambiguous_answer_ok=True,
                    scholia_faithfulness_ok=True,
                    language_and_style_ok=True,
                    approved=True,
                    issues=[],
                )
            )

            # Q2: Approved directly on round 0
            q2_draft = GeneratedQuestionDraft(
                question_type="multiple_choice",
                difficulty="hard",
                stem=(
                    "No tocante ao rompimento do nexo causal na responsabilidade civil estatal, "
                    "assinale a opção compatível com a teoria do risco administrativo:"
                ),
                options=[
                    GeneratedOptionDraft(
                        label="A",
                        text="A culpa exclusiva da vítima não afasta o dever estatal de indenizar.",
                        explanation="Incorreta: culpa exclusiva da vítima rompe o nexo causal.",
                    ),
                    GeneratedOptionDraft(
                        label="B",
                        text=(
                            "A culpa exclusiva da vítima rompe o nexo causal e exclui "
                            "a responsabilidade."
                        ),
                        explanation=(
                            "Correta conforme a bibliografia citada sobre risco administrativo."
                        ),
                    ),
                    GeneratedOptionDraft(
                        label="C",
                        text=(
                            "Concessionárias de serviço público respondem apenas "
                            "de forma subjetiva."
                        ),
                        explanation=(
                            "Incorreta: prestadoras de serviço público respondem objetivamente."
                        ),
                    ),
                    GeneratedOptionDraft(
                        label="D",
                        text=(
                            "O regresso contra o agente público prescinde de prova "
                            "de culpa ou dolo."
                        ),
                        explanation=(
                            "Incorreta: o direito de regresso exige dolo ou culpa do responsável."
                        ),
                    ),
                ],
                correct_answer="B",
                general_scholium=(
                    "A teoria do risco administrativo admite excludentes que rompem o nexo causal, "
                    "como a culpa exclusiva da vítima."
                ),
                citations=[
                    CitationDraft(
                        chunk_id=chunk_id,
                        option_label="GENERAL",
                        quoted_excerpt=(
                            "A culpa exclusiva da vítima rompe o nexo causal e exclui a "
                            "responsabilidade estatal."
                        ),
                    )
                ],
            )
            gateway.enqueue_structured(q2_draft)
            gateway.enqueue_structured(
                CriticVerdict(
                    syllabus_alignment_ok=True,
                    single_unambiguous_answer_ok=True,
                    scholia_faithfulness_ok=True,
                    language_and_style_ok=True,
                    approved=True,
                    issues=[],
                )
            )

            create_sim = await client.post(
                f"/api/v1/exams/{exam_id}/simulations",
                json={
                    "title": "Simulado Completo MVP E2E",
                    "topic_ids": [str(resp_topic_id)],
                    "question_count": 2,
                    "difficulty": "mixed",
                    "use_past_exam_style": True,
                    "time_limit_minutes": 30,
                },
            )
            assert create_sim.status_code == 202
            sim_id = UUID(create_sim.json()["simulation"]["id"])
            sim_job_id = UUID(create_sim.json()["job"]["id"])
            created_job_ids.append(sim_job_id)

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            sim_job = (await client.get(f"/api/v1/jobs/{sim_job_id}")).json()
            assert sim_job["status"] == JobStatus.READY.value, sim_job.get("error_message")
            assert sim_job["result_json"]["questions_generated"] == 2
            assert sim_job["result_json"]["citations_created"] == 2

            # ------------------------------------------------------------------
            # RF-11: Player Projection (leak-free) -> Start -> Autosave -> Submit
            # ------------------------------------------------------------------
            player = (await client.get(f"/api/v1/simulations/{sim_id}")).json()
            assert player["projection"] == "player"
            assert len(player["questions"]) == 2
            for question in player["questions"]:
                assert "correct_answer" not in question
                assert "citations" not in question

            q1_id = player["questions"][0]["id"]
            q2_id = player["questions"][1]["id"]

            assert (await client.post(f"/api/v1/simulations/{sim_id}/start")).status_code == 200
            # Q1 correct ("A"), Q2 wrong ("A" instead of "B") -> 1/2 = 50%
            assert (
                await client.put(
                    f"/api/v1/simulations/{sim_id}/answers/{q1_id}",
                    json={"selected_answer": "A", "flagged_for_review": False},
                )
            ).status_code == 200
            assert (
                await client.put(
                    f"/api/v1/simulations/{sim_id}/answers/{q2_id}",
                    json={"selected_answer": "A", "flagged_for_review": True},
                )
            ).status_code == 200

            submit_res = await client.post(f"/api/v1/simulations/{sim_id}/submit")
            assert submit_res.status_code == 200
            review = submit_res.json()

            # ------------------------------------------------------------------
            # RF-12: Detailed Review with Verifiable Scholia + Immutability
            # ------------------------------------------------------------------
            assert review["projection"] == "review"
            assert review["status"] == "completed"
            assert review["correct_count"] == 1
            assert review["wrong_count"] == 1
            assert review["blank_count"] == 0
            assert Decimal(review["net_score"]) == Decimal("1.00")
            assert Decimal(review["percentage"]) == Decimal("50.00")
            assert review["questions"][0]["citations"][0]["chunk_id"] == str(chunk_id)
            assert review["questions"][0]["citations"][0]["source_available"] is True
            assert review["questions"][0]["citations"][0]["work_title"] == (
                "Manual de Direito Administrativo"
            )

            assert (
                await client.put(
                    f"/api/v1/simulations/{sim_id}/answers/{q2_id}",
                    json={"selected_answer": "B", "flagged_for_review": False},
                )
            ).status_code == 400

            # ------------------------------------------------------------------
            # RF-13: Hierarchical Topic Performance Rollup
            # ------------------------------------------------------------------
            analytics_res = await client.get(f"/api/v1/exams/{exam_id}/analytics/topics")
            assert analytics_res.status_code == 200
            analytics_body = analytics_res.json()
            assert analytics_body["completed_simulations_count"] == 1
            parent_node = next(
                node for node in analytics_body["topics"] if node["id"] == str(parent_topic_id)
            )
            assert parent_node["total_questions"] == 2
            assert parent_node["correct_count"] == 1
            assert Decimal(parent_node["accuracy_percentage"]) == Decimal("50.00")
            assert parent_node["is_critical_gap"] is True

            # ------------------------------------------------------------------
            # RF-14: LLM Usage & Cost Analytics
            # ------------------------------------------------------------------
            usage_1 = uuid4()
            usage_2 = uuid4()
            created_usage_ids.extend([usage_1, usage_2])
            async with session_factory() as session:
                session.add_all(
                    [
                        LLMUsageLog(
                            id=usage_1,
                            owner_id=owner_id,
                            exam_id=exam_id,
                            job_id=sim_job_id,
                            agent_role="question_generator",
                            model="gemini/gemini-2.5-pro",
                            tier="strong",
                            prompt_tokens=2000,
                            completion_tokens=600,
                            estimated_cost_usd=Decimal("0.015000"),
                            latency_ms=420,
                            cached=False,
                            created_at=utc_now(),
                        ),
                        LLMUsageLog(
                            id=usage_2,
                            owner_id=owner_id,
                            exam_id=exam_id,
                            job_id=syl_job_id,
                            agent_role="syllabus_extractor",
                            model="gemini/gemini-2.5-flash",
                            tier="fast",
                            prompt_tokens=0,
                            completion_tokens=0,
                            estimated_cost_usd=Decimal("0.000000"),
                            latency_ms=8,
                            cached=True,
                            created_at=utc_now(),
                        ),
                    ]
                )
                await session.commit()

            llm_usage = (await client.get("/api/v1/analytics/llm-usage")).json()
            assert Decimal(llm_usage["daily_spent_usd"]) == Decimal("0.015000")
            assert Decimal(llm_usage["cache_hit_rate_percentage"]) == Decimal("50.00")
            assert any(item["key"] == str(exam_id) for item in llm_usage["by_exam"])

            # ------------------------------------------------------------------
            # RF-15: Chronological Agent Execution Traces Inspection
            # ------------------------------------------------------------------
            traces_res = await client.get(f"/api/v1/jobs/{sim_job_id}/traces")
            assert traces_res.status_code == 200
            traces = traces_res.json()
            # Q1: gen(0) + critic rejected(1) + gen(2) + critic approved(3); Q2: gen(0) + critic(1)
            assert len(traces) == 6
            assert any(
                t["agent_role"] == "question_critic" and t["status"] == "rejected" for t in traces
            )
            assert any(pq_id in (t["few_shot_question_ids"] or []) for t in traces)

            # ------------------------------------------------------------------
            # RF-01 + Qdrant Purge + Shared CAS Blob GC on Exam Deletion
            # ------------------------------------------------------------------
            assert await storage.exists(bib1_storage_key) is True

            del_exam1 = await client.delete(f"/api/v1/exams/{exam_id}")
            assert del_exam1.status_code == 204
            created_exam_ids.remove(exam_id)
            assert (await client.get(f"/api/v1/exams/{exam_id}")).status_code == 404

            # Qdrant vectors for exam 1 were purged, while shared CAS blob survives for exam 2!
            after_purge = await retriever.search_bibliography(
                owner_id=owner_id,
                exam_id=exam_id,
                query_text="Art. 37 § 6º responsabilidade civil",
                context=usage_ctx,
            )
            assert after_purge == []
            assert await storage.exists(bib1_storage_key) is True

            # Deleting exam 2 releases the last reference -> physical CAS blob is GC'd!
            del_exam2 = await client.delete(f"/api/v1/exams/{exam2_id}")
            assert del_exam2.status_code == 204
            created_exam_ids.remove(exam2_id)
            assert await storage.exists(bib1_storage_key) is False

    finally:
        async with session_factory() as session:
            if created_usage_ids:
                await session.execute(
                    delete(LLMUsageLog).where(LLMUsageLog.id.in_(created_usage_ids))
                )
            if created_job_ids:
                await session.execute(delete(Job).where(Job.id.in_(created_job_ids)))
            if created_exam_ids:
                await session.execute(delete(Exam).where(Exam.id.in_(created_exam_ids)))
            await session.execute(delete(SystemEmbeddingConfig))
            await session.commit()
