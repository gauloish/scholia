from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine

from scholia.core.config import Settings
from scholia.db.base import SimulationStatus, utc_now
from scholia.db.models.document import ChunkTopic, Document, DocumentChunk, StoredFile
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.models.operations import LLMUsageLog
from scholia.db.models.simulation import Simulation, SimulationAnswer, SimulationQuestion
from scholia.db.session import create_session_factory
from scholia.main import create_app


@pytest.mark.integration
async def test_analytics_recursive_topic_rollup_and_llm_usage_e2e(
    pg_engine: AsyncEngine,
) -> None:
    pg_database_url = pg_engine.url.render_as_string(hide_password=False)
    session_factory = create_session_factory(pg_engine)
    owner_id = uuid4()
    other_owner_id = uuid4()

    settings = Settings(
        app_env="test",
        database_url=pg_database_url,
        default_local_user_id=owner_id,
        max_daily_cost_usd=Decimal("5.00"),
    )

    created_exam_ids: list[UUID] = []
    created_stored_file_ids: list[UUID] = []
    created_usage_ids: list[UUID] = []

    try:
        app = create_app(settings, enable_db=True, enable_qdrant=False)

        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            now = utc_now()
            exam_a_id, exam_b_id, other_exam_id = uuid4(), uuid4(), uuid4()
            created_exam_ids.extend([exam_a_id, exam_b_id, other_exam_id])

            root_id, mid_id, leaf_a_id, leaf_b_id, untouched_id = (
                uuid4(),
                uuid4(),
                uuid4(),
                uuid4(),
                uuid4(),
            )
            stored_file_id, doc_id = uuid4(), uuid4()
            created_stored_file_ids.append(stored_file_id)
            chunk_shared_id, chunk_a_id, chunk_b_id = uuid4(), uuid4(), uuid4()

            async with session_factory() as session:
                session.add_all(
                    [
                        Exam(
                            id=exam_a_id,
                            owner_id=owner_id,
                            name="Exame A — Direito",
                            created_at=now,
                            updated_at=now,
                        ),
                        Exam(
                            id=exam_b_id,
                            owner_id=owner_id,
                            name="Exame B — TI",
                            created_at=now,
                            updated_at=now,
                        ),
                        Exam(
                            id=other_exam_id,
                            owner_id=other_owner_id,
                            name="Exame de Outro Usuário",
                            created_at=now,
                            updated_at=now,
                        ),
                    ]
                )
                await session.flush()

                # 3-level syllabus tree: root -> mid -> (leaf_a, leaf_b), plus untouched
                session.add_all(
                    [
                        SyllabusTopic(
                            id=root_id,
                            exam_id=exam_a_id,
                            parent_id=None,
                            code="1",
                            title="Direito Administrativo",
                            order_index=0,
                            depth=0,
                            created_at=now,
                            updated_at=now,
                        ),
                        SyllabusTopic(
                            id=mid_id,
                            exam_id=exam_a_id,
                            parent_id=root_id,
                            code="1.1",
                            title="Responsabilidade Civil",
                            order_index=0,
                            depth=1,
                            created_at=now,
                            updated_at=now,
                        ),
                        SyllabusTopic(
                            id=leaf_a_id,
                            exam_id=exam_a_id,
                            parent_id=mid_id,
                            code="1.1.1",
                            title="Responsabilidade Objetiva",
                            order_index=0,
                            depth=2,
                            created_at=now,
                            updated_at=now,
                        ),
                        SyllabusTopic(
                            id=leaf_b_id,
                            exam_id=exam_a_id,
                            parent_id=mid_id,
                            code="1.1.2",
                            title="Direito de Regresso",
                            order_index=1,
                            depth=2,
                            created_at=now,
                            updated_at=now,
                        ),
                        SyllabusTopic(
                            id=untouched_id,
                            exam_id=exam_a_id,
                            parent_id=root_id,
                            code="1.2",
                            title="Licitações",
                            order_index=1,
                            depth=1,
                            created_at=now,
                            updated_at=now,
                        ),
                    ]
                )
                await session.flush()

                # Seed 3 active chunks (1 shared across leaf_a and leaf_b for deduplication test)
                sha = f"{uuid4().hex}{uuid4().hex}"
                session.add(
                    StoredFile(
                        id=stored_file_id,
                        sha256=sha,
                        storage_key=f"blobs/{sha[:2]}/{sha}",
                        mime_type="text/markdown",
                        size_bytes=512,
                        created_at=now,
                    )
                )
                await session.flush()
                session.add(
                    Document(
                        id=doc_id,
                        owner_id=owner_id,
                        exam_id=exam_a_id,
                        stored_file_id=stored_file_id,
                        doc_type="bibliography",
                        sha256=sha,
                        original_filename="manual.md",
                        work_title="Manual de Direito Administrativo",
                        status="ready",
                        created_at=now,
                        updated_at=now,
                    )
                )
                await session.flush()
                for idx, cid in enumerate([chunk_shared_id, chunk_a_id, chunk_b_id]):
                    session.add(
                        DocumentChunk(
                            id=cid,
                            exam_id=exam_a_id,
                            document_id=doc_id,
                            chunk_index=idx,
                            content=f"Trecho bibliográfico {idx}",
                            content_hash=f"{uuid4().hex}{uuid4().hex}",
                            token_count=20,
                            work_title="Manual de Direito Administrativo",
                            is_active=True,
                            created_at=now,
                        )
                    )
                await session.flush()
                session.add_all(
                    [
                        ChunkTopic(chunk_id=chunk_shared_id, topic_id=leaf_a_id, source="manual"),
                        ChunkTopic(chunk_id=chunk_shared_id, topic_id=leaf_b_id, source="manual"),
                        ChunkTopic(chunk_id=chunk_a_id, topic_id=leaf_a_id, source="manual"),
                        ChunkTopic(chunk_id=chunk_b_id, topic_id=leaf_b_id, source="manual"),
                    ]
                )

                # Seed 2 completed simulations + 1 in_progress simulation (must be excluded!)
                sim1_id, sim2_id, sim3_id = uuid4(), uuid4(), uuid4()
                for sid, title, status_val in [
                    (sim1_id, "Simulado 1", SimulationStatus.COMPLETED.value),
                    (sim2_id, "Simulado 2", SimulationStatus.COMPLETED.value),
                    (sim3_id, "Simulado Em Andamento", SimulationStatus.IN_PROGRESS.value),
                ]:
                    session.add(
                        Simulation(
                            id=sid,
                            owner_id=owner_id,
                            exam_id=exam_a_id,
                            title=title,
                            status=status_val,
                            question_format="multiple_choice",
                            options_count=4,
                            wrong_answer_penalty=Decimal("0.00"),
                            allow_blank=True,
                            requested_question_count=5,
                            difficulty="mixed",
                            use_past_exam_style=False,
                            selected_topic_ids=[str(root_id)],
                            created_at=now,
                            updated_at=now,
                        )
                    )
                await session.flush()

                def _make_q(
                    sim_id: UUID,
                    topic_id: UUID | None,
                    order_idx: int,
                ) -> SimulationQuestion:
                    return SimulationQuestion(
                        id=uuid4(),
                        simulation_id=sim_id,
                        topic_id=topic_id,
                        topic_title_snapshot="Snapshot",
                        order_index=order_idx,
                        question_type="multiple_choice",
                        difficulty="medium",
                        stem=f"Enunciado {order_idx}",
                        options_json=[{"label": "A", "text": "A", "explanation": "Exp"}],
                        correct_answer="A",
                        general_scholium="Escólio",
                        refinement_rounds=0,
                        created_at=now,
                    )

                # Sim 1: leaf_a (1 right, 1 wrong), leaf_b (1 wrong), mid (1 right), orphan (blank)
                q1 = _make_q(sim1_id, leaf_a_id, 0)
                q2 = _make_q(sim1_id, leaf_a_id, 1)
                q3 = _make_q(sim1_id, leaf_b_id, 2)
                q4 = _make_q(sim1_id, mid_id, 3)
                q5 = _make_q(sim1_id, None, 4)  # Deleted topic -> contributes to overall only!
                # Sim 2: leaf_a (1 right), leaf_b (1 blank without SimulationAnswer row!)
                q6 = _make_q(sim2_id, leaf_a_id, 0)
                q7 = _make_q(sim2_id, leaf_b_id, 1)
                # Sim 3 (in_progress): leaf_b (1 right — MUST BE EXCLUDED!)
                q8 = _make_q(sim3_id, leaf_b_id, 0)

                session.add_all([q1, q2, q3, q4, q5, q6, q7, q8])
                await session.flush()

                session.add_all(
                    [
                        SimulationAnswer(
                            simulation_id=sim1_id,
                            simulation_question_id=q1.id,
                            selected_answer="A",
                            is_correct=True,
                            score_delta=Decimal("1.00"),
                            answered_at=now,
                        ),
                        SimulationAnswer(
                            simulation_id=sim1_id,
                            simulation_question_id=q2.id,
                            selected_answer="B",
                            is_correct=False,
                            score_delta=Decimal("0.00"),
                            answered_at=now,
                        ),
                        SimulationAnswer(
                            simulation_id=sim1_id,
                            simulation_question_id=q3.id,
                            selected_answer="B",
                            is_correct=False,
                            score_delta=Decimal("0.00"),
                            answered_at=now,
                        ),
                        SimulationAnswer(
                            simulation_id=sim1_id,
                            simulation_question_id=q4.id,
                            selected_answer="A",
                            is_correct=True,
                            score_delta=Decimal("1.00"),
                            answered_at=now,
                        ),
                        SimulationAnswer(
                            simulation_id=sim1_id,
                            simulation_question_id=q5.id,
                            selected_answer=None,
                            is_correct=None,
                            score_delta=Decimal("0.00"),
                            answered_at=now,
                        ),
                        SimulationAnswer(
                            simulation_id=sim2_id,
                            simulation_question_id=q6.id,
                            selected_answer="A",
                            is_correct=True,
                            score_delta=Decimal("1.00"),
                            answered_at=now,
                        ),
                        # q7 intentionally lacks a SimulationAnswer row (blank via LEFT JOIN)
                        SimulationAnswer(
                            simulation_id=sim3_id,
                            simulation_question_id=q8.id,
                            selected_answer="A",
                            is_correct=True,
                            score_delta=Decimal("1.00"),
                            answered_at=now,
                        ),
                    ]
                )

                # Seed LLMUsageLog entries across exams, roles, models, cache hits, days, and owners
                usage_rows = [
                    LLMUsageLog(
                        id=uuid4(),
                        owner_id=owner_id,
                        exam_id=exam_a_id,
                        agent_role="question_generator",
                        model="gemini/gemini-2.5-pro",
                        tier="strong",
                        prompt_tokens=1000,
                        completion_tokens=500,
                        estimated_cost_usd=Decimal("0.400000"),
                        latency_ms=800,
                        cached=False,
                        created_at=now,
                    ),
                    LLMUsageLog(
                        id=uuid4(),
                        owner_id=owner_id,
                        exam_id=exam_a_id,
                        agent_role="syllabus_extractor",
                        model="gemini/gemini-2.5-flash",
                        tier="fast",
                        prompt_tokens=800,
                        completion_tokens=200,
                        estimated_cost_usd=Decimal("0.000000"),
                        latency_ms=15,
                        cached=True,
                        created_at=now,
                    ),
                    LLMUsageLog(
                        id=uuid4(),
                        owner_id=owner_id,
                        exam_id=exam_b_id,
                        agent_role="question_critic",
                        model="gemini/gemini-2.5-pro",
                        tier="critic",
                        prompt_tokens=1200,
                        completion_tokens=300,
                        estimated_cost_usd=Decimal("0.600000"),
                        latency_ms=650,
                        cached=False,
                        created_at=now - timedelta(days=2),
                    ),
                    LLMUsageLog(
                        id=uuid4(),
                        owner_id=owner_id,
                        exam_id=None,
                        agent_role="embeddings",
                        model="openai/text-embedding-3-small",
                        tier="embedding",
                        prompt_tokens=500,
                        completion_tokens=0,
                        estimated_cost_usd=Decimal("0.100000"),
                        latency_ms=120,
                        cached=False,
                        created_at=now,
                    ),
                    # Outside 30-day window (45 days ago)
                    LLMUsageLog(
                        id=uuid4(),
                        owner_id=owner_id,
                        exam_id=exam_a_id,
                        agent_role="question_generator",
                        model="gemini/gemini-2.5-pro",
                        tier="strong",
                        prompt_tokens=4000,
                        completion_tokens=1000,
                        estimated_cost_usd=Decimal("5.000000"),
                        latency_ms=900,
                        cached=False,
                        created_at=now - timedelta(days=45),
                    ),
                    # Different owner -> MUST be completely isolated!
                    LLMUsageLog(
                        id=uuid4(),
                        owner_id=other_owner_id,
                        exam_id=other_exam_id,
                        agent_role="question_generator",
                        model="openai/gpt-4.1",
                        tier="strong",
                        prompt_tokens=9999,
                        completion_tokens=9999,
                        estimated_cost_usd=Decimal("9.990000"),
                        latency_ms=999,
                        cached=False,
                        created_at=now,
                    ),
                ]
                created_usage_ids.extend(row.id for row in usage_rows)
                session.add_all(usage_rows)
                await session.commit()

            # --------------------------------------------------------------
            # 1. Verify GET /api/v1/exams/{exam_id}/analytics/topics (RF-13)
            # --------------------------------------------------------------
            topics_res = await client.get(f"/api/v1/exams/{exam_a_id}/analytics/topics")
            assert topics_res.status_code == 200
            t_body = topics_res.json()

            assert t_body["completed_simulations_count"] == 2
            assert t_body["total_questions_evaluated"] == 7
            assert t_body["overall_answered_count"] == 5
            assert t_body["overall_correct_count"] == 3
            assert t_body["overall_wrong_count"] == 2
            assert t_body["overall_blank_count"] == 2
            assert Decimal(t_body["overall_accuracy_percentage"]) == Decimal("42.86")
            assert t_body["critical_topic_ids"] == [str(root_id), str(mid_id), str(leaf_b_id)]

            assert len(t_body["topics"]) == 1
            root_node = t_body["topics"][0]
            assert root_node["id"] == str(root_id)
            assert root_node["direct_total_questions"] == 0
            assert root_node["direct_accuracy_percentage"] is None
            assert root_node["total_questions"] == 6
            assert root_node["correct_count"] == 3
            assert root_node["wrong_count"] == 2
            assert root_node["blank_count"] == 1
            assert Decimal(root_node["accuracy_percentage"]) == Decimal("50.00")
            assert root_node["is_critical_gap"] is True
            assert root_node["total_chunk_count"] == 3  # Deduplicated shared chunk!

            mid_node, untouched_node = root_node["children"]
            assert untouched_node["id"] == str(untouched_id)
            assert untouched_node["total_questions"] == 0
            assert untouched_node["accuracy_percentage"] is None
            assert untouched_node["is_critical_gap"] is False

            assert mid_node["id"] == str(mid_id)
            assert mid_node["direct_total_questions"] == 1
            assert Decimal(mid_node["direct_accuracy_percentage"]) == Decimal("100.00")
            assert mid_node["total_questions"] == 6
            assert Decimal(mid_node["accuracy_percentage"]) == Decimal("50.00")
            assert mid_node["is_critical_gap"] is True
            assert mid_node["total_chunk_count"] == 3

            leaf_a_node, leaf_b_node = mid_node["children"]
            assert leaf_a_node["id"] == str(leaf_a_id)
            assert leaf_a_node["total_questions"] == 3
            assert leaf_a_node["correct_count"] == 2
            assert leaf_a_node["wrong_count"] == 1
            assert leaf_a_node["blank_count"] == 0
            assert Decimal(leaf_a_node["accuracy_percentage"]) == Decimal("66.67")
            assert leaf_a_node["is_critical_gap"] is False
            assert leaf_a_node["direct_chunk_count"] == 2

            assert leaf_b_node["id"] == str(leaf_b_id)
            assert leaf_b_node["total_questions"] == 2
            assert leaf_b_node["correct_count"] == 0
            assert leaf_b_node["wrong_count"] == 1
            assert leaf_b_node["blank_count"] == 1
            assert Decimal(leaf_b_node["accuracy_percentage"]) == Decimal("0.00")
            assert leaf_b_node["is_critical_gap"] is True
            assert leaf_b_node["direct_chunk_count"] == 2

            # Foreign owner exam isolation -> 404
            foreign_topics = await client.get(f"/api/v1/exams/{other_exam_id}/analytics/topics")
            assert foreign_topics.status_code == 404

            # --------------------------------------------------------------
            # 2. Verify GET /api/v1/analytics/llm-usage (RF-14)
            # --------------------------------------------------------------
            usage_res = await client.get("/api/v1/analytics/llm-usage")
            assert usage_res.status_code == 200
            u_body = usage_res.json()

            assert u_body["window_days"] == 30
            assert u_body["exam_id"] is None
            assert Decimal(u_body["daily_spent_usd"]) == Decimal("0.500000")
            assert Decimal(u_body["daily_cap_usd"]) == Decimal("5.000000")
            assert Decimal(u_body["daily_remaining_usd"]) == Decimal("4.500000")
            assert Decimal(u_body["daily_utilization_percentage"]) == Decimal("10.00")
            assert u_body["period_call_count"] == 4
            assert u_body["period_cached_call_count"] == 1
            assert Decimal(u_body["cache_hit_rate_percentage"]) == Decimal("25.00")
            assert u_body["total_prompt_tokens"] == 3500
            assert u_body["total_completion_tokens"] == 1000
            assert u_body["total_tokens"] == 4500
            assert Decimal(u_body["total_cost_usd"]) == Decimal("1.100000")

            assert [b["key"] for b in u_body["by_exam"]] == [
                str(exam_b_id),
                str(exam_a_id),
                "unassigned",
            ]
            assert u_body["by_exam"][0]["label"] == "Exame B — TI"
            assert u_body["by_exam"][1]["label"] == "Exame A — Direito"
            assert len(u_body["by_agent_role"]) == 4
            assert len(u_body["by_model"]) == 3

            # Exam-filtered window (daily_spent_usd stays owner-wide!)
            filtered_res = await client.get(
                "/api/v1/analytics/llm-usage",
                params={"exam_id": str(exam_a_id), "days": 7},
            )
            assert filtered_res.status_code == 200
            f_body = filtered_res.json()
            assert Decimal(f_body["daily_spent_usd"]) == Decimal("0.500000")
            assert f_body["period_call_count"] == 2
            assert f_body["period_cached_call_count"] == 1
            assert Decimal(f_body["cache_hit_rate_percentage"]) == Decimal("50.00")
            assert Decimal(f_body["total_cost_usd"]) == Decimal("0.400000")

            # Expanded 60-day window includes the 45-day-old row
            wide_res = await client.get("/api/v1/analytics/llm-usage", params={"days": 60})
            assert wide_res.status_code == 200
            assert Decimal(wide_res.json()["total_cost_usd"]) == Decimal("6.100000")

            # Foreign owner exam filter -> 404
            foreign_usage = await client.get(
                "/api/v1/analytics/llm-usage",
                params={"exam_id": str(other_exam_id)},
            )
            assert foreign_usage.status_code == 404

    finally:
        async with session_factory() as session:
            if created_usage_ids:
                await session.execute(
                    delete(LLMUsageLog).where(LLMUsageLog.id.in_(created_usage_ids))
                )
            if created_exam_ids:
                await session.execute(delete(Exam).where(Exam.id.in_(created_exam_ids)))
            if created_stored_file_ids:
                await session.execute(
                    delete(StoredFile).where(StoredFile.id.in_(created_stored_file_ids))
                )
            await session.commit()
