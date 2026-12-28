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

from scholia.ai.agents.critic import CriticVerdict
from scholia.ai.agents.generator import (
    CitationDraft,
    GeneratedOptionDraft,
    GeneratedQuestionDraft,
)
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.core.config import Settings
from scholia.db.base import JobStatus, utc_now
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.models.operations import Job, LLMUsageLog, SystemEmbeddingConfig
from scholia.db.models.simulation import Simulation
from scholia.db.session import create_session_factory
from scholia.main import create_app
from scholia.modules.ingestion.parsers.hybrid_pdf_parser import HybridDocumentParser
from scholia.modules.jobs.runner import JobWorker
from scholia.worker import build_default_handlers


@pytest.mark.integration
async def test_simulations_lifecycle_prevalidation_scoring_and_scholia_survival_e2e(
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
            # 1. Create a Cebraspe true_false exam (penalty = 1.00)
            exam_res = await client.post(
                "/api/v1/exams",
                json={
                    "name": "Concurso PF PR-12 E2E",
                    "board": "Cebraspe",
                    "default_question_format": "true_false",
                    "wrong_answer_penalty": "1.00",
                    "allow_blank": True,
                },
            )
            assert exam_res.status_code == 201
            exam_id = UUID(exam_res.json()["id"])
            created_exam_ids.append(exam_id)

            # 2. Seed a 2-level syllabus tree: parent -> child (covered), sibling (uncovered)
            parent_res = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"code": "1", "title": "Direito Administrativo"},
            )
            assert parent_res.status_code == 201
            parent_id = UUID(parent_res.json()["id"])

            child_res = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={
                    "parent_id": str(parent_id),
                    "code": "1.1",
                    "title": "Responsabilidade Civil Objetiva do Estado",
                },
            )
            assert child_res.status_code == 201
            child_id = UUID(child_res.json()["id"])

            uncovered_res = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"code": "2", "title": "Tópico Sem Bibliografia"},
            )
            assert uncovered_res.status_code == 201
            uncovered_id = UUID(uncovered_res.json()["id"])

            # 3. Upload & ingest real bibliography document linked to child_id
            bib_md = (
                "# Capítulo 14 — Responsabilidade Extracontratual\n\n"
                "## 14.2 Teoria do Risco Administrativo\n\n"
                "O Art. 37, § 6º da Constituição Federal consagra a responsabilidade civil "
                "objetiva das pessoas jurídicas de direito público e das de direito privado "
                "prestadoras de serviços públicos pelos danos que seus agentes causarem a "
                "terceiros, assegurado o direito de regresso nos casos de dolo ou culpa.\n"
            ).encode()
            upload_res = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("curso_dir_adm.md", bib_md, "text/markdown")},
                data={
                    "doc_type": "bibliography",
                    "work_title": "Curso de Direito Administrativo",
                    "author": "Maria Sylvia Zanella Di Pietro",
                    "topic_ids": [str(child_id)],
                },
            )
            assert upload_res.status_code == 202
            bib_doc_id = UUID(upload_res.json()["document"]["id"])
            bib_job_id = UUID(upload_res.json()["job"]["id"])
            created_job_ids.append(bib_job_id)

            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            chunks_res = await client.get(f"/api/v1/exams/{exam_id}/documents/{bib_doc_id}/chunks")
            assert chunks_res.status_code == 200
            chunks = chunks_res.json()["items"]
            assert len(chunks) >= 1
            assert str(child_id) in chunks[0]["topic_ids"]
            chunk_id = UUID(chunks[0]["id"])

            # 4. RF-09 Pre-validation: uncovered topic -> 422 insufficient_bibliography, zero jobs
            res_422 = await client.post(
                f"/api/v1/exams/{exam_id}/simulations",
                json={
                    "title": "Simulado Bloqueado",
                    "topic_ids": [str(uncovered_id)],
                    "question_count": 2,
                },
            )
            assert res_422.status_code == 422
            assert res_422.json()["error_code"] == "insufficient_bibliography"
            assert res_422.json()["meta"]["uncovered_topic_ids"] == [str(uncovered_id)]

            # 5. Subtree coverage: selecting parent_id (covered via child_id!) -> 202 Accepted
            excerpt = (
                "responsabilidade civil objetiva das pessoas jurídicas de direito público "
                "e das de direito privado prestadoras de serviços públicos"
            )
            for idx, (answer, stem) in enumerate(
                [
                    (
                        "TRUE",
                        "Segundo o Art. 37, § 6º da Constituição Federal, as pessoas jurídicas "
                        "de direito público respondem objetivamente pelos danos que seus agentes, "
                        "nessa qualidade, causarem a terceiros, assegurado o direito de regresso.",
                    ),
                    (
                        "FALSE",
                        "De acordo com a Constituição Federal, a responsabilidade civil do Estado "
                        "depende da comprovação de dolo ou culpa do agente público causador do "
                        "dano perante o terceiro lesado, sendo subjetiva como regra geral.",
                    ),
                ]
            ):
                gateway.enqueue_structured(
                    GeneratedQuestionDraft(
                        question_type="true_false",
                        difficulty="medium",
                        stem=stem,
                        options=[
                            GeneratedOptionDraft(
                                label="TRUE",
                                text="Certo",
                                explanation=f"Explicação TRUE questão {idx + 1}.",
                            ),
                            GeneratedOptionDraft(
                                label="FALSE",
                                text="Errado",
                                explanation=f"Explicação FALSE questão {idx + 1}.",
                            ),
                        ],
                        correct_answer=answer,
                        general_scholium=(
                            f"Escólio #{idx + 1}: o Art. 37, § 6º da CF/88 adota a teoria do "
                            "risco administrativo com responsabilidade civil objetiva."
                        ),
                        citations=[
                            CitationDraft(
                                chunk_id=chunk_id,
                                option_label="GENERAL",
                                quoted_excerpt=excerpt,
                            )
                        ],
                    )
                )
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

            create_res = await client.post(
                f"/api/v1/exams/{exam_id}/simulations",
                json={
                    "title": "Simulado Cebraspe Responsabilidade Civil",
                    "topic_ids": [str(parent_id)],
                    "question_count": 2,
                    "difficulty": "medium",
                    "use_past_exam_style": False,
                    "time_limit_minutes": 20,
                },
            )
            assert create_res.status_code == 202
            sim_id = UUID(create_res.json()["simulation"]["id"])
            sim_job_id = UUID(create_res.json()["job"]["id"])
            created_job_ids.append(sim_job_id)

            # 6. Execute worker for generate_simulation job (passes DB citation trigger!)
            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            async with session_factory() as session:
                finished_job = await session.get(Job, sim_job_id)
                assert finished_job is not None
                assert finished_job.status == JobStatus.READY.value, finished_job.error_message
                assert finished_job.result_json is not None
                assert finished_job.result_json["questions_generated"] == 2
                assert finished_job.result_json["citations_created"] == 2

                sim_row = await session.get(Simulation, sim_id)
                assert sim_row is not None
                assert sim_row.status == "ready"

            # 7. GET while ready -> leak-free player projection
            player_res = await client.get(f"/api/v1/simulations/{sim_id}")
            assert player_res.status_code == 200
            player_body = player_res.json()
            assert player_body["projection"] == "player"
            assert player_body["status"] == "ready"
            assert len(player_body["questions"]) == 2
            for q in player_body["questions"]:
                assert "correct_answer" not in q
                assert "general_scholium" not in q
                assert "citations" not in q
                assert all("explanation" not in opt for opt in q["options"])

            q1_id = player_body["questions"][0]["id"]
            q2_id = player_body["questions"][1]["id"]

            # 8. Start -> Autosave (Q1 WRONG = FALSE, Q2 WRONG = TRUE -> raw=-2.00, net=0.00)
            start_res = await client.post(f"/api/v1/simulations/{sim_id}/start")
            assert start_res.status_code == 200
            assert start_res.json()["status"] == "in_progress"

            # Autosave Q1 twice (idempotent upsert) -> FALSE (wrong; expected TRUE)
            put_a = await client.put(
                f"/api/v1/simulations/{sim_id}/answers/{q1_id}",
                json={"selected_answer": "TRUE", "flagged_for_review": True},
            )
            assert put_a.status_code == 200
            put_b = await client.put(
                f"/api/v1/simulations/{sim_id}/answers/{q1_id}",
                json={"selected_answer": "FALSE", "flagged_for_review": False},
            )
            assert put_b.status_code == 200
            assert put_b.json()["selected_answer"] == "FALSE"

            # Autosave Q2 -> TRUE (wrong; expected FALSE)
            put_c = await client.put(
                f"/api/v1/simulations/{sim_id}/answers/{q2_id}",
                json={"selected_answer": "TRUE", "flagged_for_review": True},
            )
            assert put_c.status_code == 200

            # 9. Submit -> completed, Cebraspe negative raw_score=-2.00, net_score=0.00
            submit_res = await client.post(f"/api/v1/simulations/{sim_id}/submit")
            assert submit_res.status_code == 200
            review_body = submit_res.json()
            assert review_body["projection"] == "review"
            assert review_body["status"] == "completed"
            assert review_body["correct_count"] == 0
            assert review_body["wrong_count"] == 2
            assert review_body["blank_count"] == 0
            assert Decimal(review_body["raw_score"]) == Decimal("-2.00")
            assert Decimal(review_body["net_score"]) == Decimal("0.00")
            assert Decimal(review_body["percentage"]) == Decimal("0.00")

            first_cit = review_body["questions"][0]["citations"][0]
            assert first_cit["chunk_id"] == str(chunk_id)
            assert first_cit["source_available"] is True
            assert first_cit["work_title"] == "Curso de Direito Administrativo"
            assert first_cit["author"] == "Maria Sylvia Zanella Di Pietro"
            assert first_cit["chapter"] == "Capítulo 14 — Responsabilidade Extracontratual"

            # 10. Post-submit immutability verified
            mut_res = await client.put(
                f"/api/v1/simulations/{sim_id}/answers/{q1_id}",
                json={"selected_answer": "TRUE", "flagged_for_review": False},
            )
            assert mut_res.status_code == 400
            assert mut_res.json()["error_code"] == "invalid_state_transition"

            # 11. Scholia Preservation (RF-12 / RNF-02): Delete the source book!
            del_doc_res = await client.delete(f"/api/v1/exams/{exam_id}/documents/{bib_doc_id}")
            assert del_doc_res.status_code == 204

            # GET simulation still succeeds with intact snapshots & source_available=False!
            after_doc_del = await client.get(f"/api/v1/simulations/{sim_id}")
            assert after_doc_del.status_code == 200
            survived = after_doc_del.json()["questions"][0]["citations"][0]
            assert survived["chunk_id"] is None
            assert survived["source_available"] is False
            assert survived["work_title"] == "Curso de Direito Administrativo"
            assert survived["author"] == "Maria Sylvia Zanella Di Pietro"
            assert survived["chapter"] == "Capítulo 14 — Responsabilidade Extracontratual"
            assert survived["section"] == "14.2 Teoria do Risco Administrativo"
            assert excerpt in survived["quoted_excerpt"]

            # 12. Budget guard enforcement (429 budget_exceeded) on subsequent creation
            bib_md_2 = (
                "# Capítulo 1 — Manual Complementar\n\n"
                "Conteúdo ativo para validar o bloqueio financeiro diário na geração.\n"
            ).encode()
            up_bib_2 = await client.post(
                f"/api/v1/exams/{exam_id}/documents",
                files={"file": ("manual_2.md", bib_md_2, "text/markdown")},
                data={
                    "doc_type": "bibliography",
                    "work_title": "Manual 2",
                    "topic_ids": [str(child_id)],
                },
            )
            assert up_bib_2.status_code == 202
            created_job_ids.append(UUID(up_bib_2.json()["job"]["id"]))
            assert await worker.poll_once() is True
            await worker.wait_for_active_jobs()

            usage_id = uuid4()
            created_usage_ids.append(usage_id)
            async with session_factory() as session:
                session.add(
                    LLMUsageLog(
                        id=usage_id,
                        owner_id=owner_id,
                        exam_id=exam_id,
                        agent_role="question_generator",
                        model="openai/gpt-4.1-mini",
                        tier="strong",
                        prompt_tokens=1000,
                        completion_tokens=500,
                        estimated_cost_usd=Decimal("12.500000"),
                        latency_ms=100,
                        cached=False,
                        created_at=utc_now(),
                    )
                )
                await session.commit()

            res_429 = await client.post(
                f"/api/v1/exams/{exam_id}/simulations",
                json={
                    "title": "Simulado Acima do Orçamento",
                    "topic_ids": [str(parent_id)],
                    "question_count": 1,
                },
            )
            assert res_429.status_code == 429
            assert res_429.json()["error_code"] == "budget_exceeded"

            # 13. Delete simulation -> 204 and confirm 404
            del_sim_res = await client.delete(f"/api/v1/simulations/{sim_id}")
            assert del_sim_res.status_code == 204
            gone_sim_res = await client.get(f"/api/v1/simulations/{sim_id}")
            assert gone_sim_res.status_code == 404

            # Verify syllabus topic still exists cleanly
            async with session_factory() as session:
                remaining_topics = (
                    await session.scalars(
                        select(SyllabusTopic).where(SyllabusTopic.exam_id == exam_id)
                    )
                ).all()
                assert len(remaining_topics) == 3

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
