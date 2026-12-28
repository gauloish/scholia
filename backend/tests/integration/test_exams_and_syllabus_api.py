from __future__ import annotations

import hashlib
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from tests.fakes.storage import InMemoryStorageService

from scholia.core.config import Settings
from scholia.db.base import DocType, QuestionFormat, SimulationStatus, TopicLinkSource
from scholia.db.models import (
    ChunkTopic,
    Document,
    DocumentChunk,
    Exam,
    PastQuestion,
    PastQuestionTopic,
    Simulation,
    StoredFile,
    SyllabusTopic,
)
from scholia.db.session import create_session_factory
from scholia.main import create_app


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
async def test_exams_crud_owner_isolation_stats_coverage_and_cascade_delete(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    db_url = str(pg_engine.url.render_as_string(hide_password=False))
    owner_a = uuid4()
    owner_b = uuid4()
    exam_ids: list[UUID] = []
    stored_file_ids: list[UUID] = []

    storage = InMemoryStorageService()
    app_a = create_app(
        Settings(app_env="test", database_url=db_url, default_local_user_id=owner_a),
        enable_db=True,
        storage_service=storage,
    )
    app_b = create_app(
        Settings(app_env="test", database_url=db_url, default_local_user_id=owner_b),
        enable_db=True,
        storage_service=storage,
    )

    try:
        async with (
            app_a.router.lifespan_context(app_a),
            app_b.router.lifespan_context(app_b),
            AsyncClient(
                transport=ASGITransport(app=app_a), base_url="http://testserver"
            ) as client_a,
            AsyncClient(
                transport=ASGITransport(app=app_b), base_url="http://testserver"
            ) as client_b,
        ):
            # 1. Create exam as Owner A
            create_res = await client_a.post(
                "/api/v1/exams",
                json={
                    "name": "SEFAZ Auditor Fiscal",
                    "description": "Concurso estadual",
                    "institution": "SEFAZ",
                    "board": "FGV",
                    "target_year": 2026,
                    "language": "pt-BR",
                    "default_question_format": "multiple_choice",
                    "options_count": 5,
                    "wrong_answer_penalty": "0.00",
                    "allow_blank": True,
                },
            )
            assert create_res.status_code == 201
            exam_id = UUID(create_res.json()["id"])
            exam_ids.append(exam_id)

            # 2. Owner B cannot view, update, delete, or list Owner A's exam
            assert (await client_b.get("/api/v1/exams")).json()["total"] == 0
            assert (await client_b.get(f"/api/v1/exams/{exam_id}")).status_code == 404
            assert (
                await client_b.patch(f"/api/v1/exams/{exam_id}", json={"name": "Hijacked"})
            ).status_code == 404
            assert (await client_b.delete(f"/api/v1/exams/{exam_id}")).status_code == 404
            assert (await client_b.get(f"/api/v1/exams/{exam_id}/syllabus")).status_code == 404

            # 3. Seed syllabus topics, bibliography chunks (active + inactive), past questions,
            #    and simulations to validate real SQL aggregations and coverage rollup
            root_1_res = await client_a.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"code": "1", "title": "Direito Tributario"},
            )
            root_2_res = await client_a.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"code": "2", "title": "Contabilidade Publica"},
            )
            root_1_id = UUID(root_1_res.json()["id"])
            root_2_id = UUID(root_2_res.json()["id"])

            child_1a_res = await client_a.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"parent_id": str(root_1_id), "code": "1.1", "title": "Principios"},
            )
            child_1b_res = await client_a.post(
                f"/api/v1/exams/{exam_id}/syllabus/topics",
                json={"parent_id": str(root_1_id), "code": "1.2", "title": "Obrigacao Tributaria"},
            )
            child_1a_id = UUID(child_1a_res.json()["id"])
            child_1b_id = UUID(child_1b_res.json()["id"])

            async with session_factory() as session:
                sha = hashlib.sha256(f"sefaz-book-{uuid4()}".encode()).hexdigest()
                blob = StoredFile(
                    sha256=sha,
                    storage_key=f"blobs/{sha[:2]}/{sha}",
                    mime_type="application/pdf",
                    size_bytes=4096,
                )
                session.add(blob)
                await session.flush()
                stored_file_ids.append(blob.id)

                doc = Document(
                    owner_id=owner_a,
                    exam_id=exam_id,
                    stored_file_id=blob.id,
                    doc_type=DocType.BIBLIOGRAPHY.value,
                    sha256=sha,
                    original_filename="tributario.pdf",
                    work_title="Curso de Direito Tributario",
                )
                session.add(doc)
                await session.flush()

                shared_chunk = DocumentChunk(
                    exam_id=exam_id,
                    document_id=doc.id,
                    chunk_index=0,
                    content="Art. 150 da CF: principio da legalidade tributaria.",
                    content_hash=hashlib.sha256(b"c0").hexdigest(),
                    token_count=20,
                    work_title="Curso de Direito Tributario",
                    page_start=10,
                    page_end=10,
                    is_active=True,
                )
                inactive_chunk = DocumentChunk(
                    exam_id=exam_id,
                    document_id=doc.id,
                    chunk_index=1,
                    content="Trecho desativado.",
                    content_hash=hashlib.sha256(b"c1").hexdigest(),
                    token_count=10,
                    work_title="Curso de Direito Tributario",
                    page_start=11,
                    page_end=11,
                    is_active=False,
                )
                session.add_all([shared_chunk, inactive_chunk])
                await session.flush()

                # Link shared_chunk to BOTH child_1a and child_1b; inactive_chunk to root_2
                session.add_all(
                    [
                        ChunkTopic(
                            chunk_id=shared_chunk.id,
                            topic_id=child_1a_id,
                            source=TopicLinkSource.MANUAL.value,
                        ),
                        ChunkTopic(
                            chunk_id=shared_chunk.id,
                            topic_id=child_1b_id,
                            source=TopicLinkSource.MANUAL.value,
                        ),
                        ChunkTopic(
                            chunk_id=inactive_chunk.id,
                            topic_id=root_2_id,
                            source=TopicLinkSource.MANUAL.value,
                        ),
                    ]
                )

                pq_active = PastQuestion(
                    exam_id=exam_id,
                    document_id=doc.id,
                    question_type=QuestionFormat.MULTIPLE_CHOICE.value,
                    stem="Questao ativa FGV",
                    is_active=True,
                )
                pq_inactive = PastQuestion(
                    exam_id=exam_id,
                    document_id=doc.id,
                    question_type=QuestionFormat.MULTIPLE_CHOICE.value,
                    stem="Questao anulada",
                    is_active=False,
                )
                session.add_all([pq_active, pq_inactive])
                await session.flush()

                session.add_all(
                    [
                        PastQuestionTopic(
                            past_question_id=pq_active.id,
                            topic_id=child_1a_id,
                            source=TopicLinkSource.AUTO.value,
                        ),
                        PastQuestionTopic(
                            past_question_id=pq_inactive.id,
                            topic_id=root_2_id,
                            source=TopicLinkSource.AUTO.value,
                        ),
                    ]
                )

                sim_done_1 = Simulation(
                    owner_id=owner_a,
                    exam_id=exam_id,
                    title="Simulado 1",
                    status=SimulationStatus.COMPLETED.value,
                    question_format=QuestionFormat.MULTIPLE_CHOICE.value,
                    requested_question_count=10,
                    percentage=Decimal("70.00"),
                )
                sim_done_2 = Simulation(
                    owner_id=owner_a,
                    exam_id=exam_id,
                    title="Simulado 2",
                    status=SimulationStatus.COMPLETED.value,
                    question_format=QuestionFormat.MULTIPLE_CHOICE.value,
                    requested_question_count=10,
                    percentage=Decimal("90.00"),
                )
                sim_draft = Simulation(
                    owner_id=owner_a,
                    exam_id=exam_id,
                    title="Simulado em andamento",
                    status=SimulationStatus.IN_PROGRESS.value,
                    question_format=QuestionFormat.MULTIPLE_CHOICE.value,
                    requested_question_count=5,
                )
                session.add_all([sim_done_1, sim_done_2, sim_draft])
                await session.commit()

            # 4. Verify list stats and detail coverage
            list_res = await client_a.get("/api/v1/exams")
            assert list_res.status_code == 200
            item = list_res.json()["items"][0]
            assert item["stats"] == {
                "topic_count": 4,
                "document_count": 1,
                "completed_simulation_count": 2,
                "average_accuracy_pct": "80.00",
            }

            detail_res = await client_a.get(f"/api/v1/exams/{exam_id}")
            assert detail_res.status_code == 200
            # Covered topics: root_1 (via children), child_1a, child_1b -> 3 of 4 (75.00%)
            # root_2 only has an inactive chunk, so it remains uncovered.
            assert detail_res.json()["coverage"] == {
                "total_topics": 4,
                "covered_topics": 3,
                "uncovered_topics": 1,
                "active_chunk_count": 1,
                "active_past_question_count": 1,
                "coverage_ratio_pct": "75.00",
            }

            # 5. Verify syllabus tree deduplicated rollups
            tree_res = await client_a.get(f"/api/v1/exams/{exam_id}/syllabus")
            assert tree_res.status_code == 200
            roots = tree_res.json()
            assert [r["id"] for r in roots] == [str(root_1_id), str(root_2_id)]
            assert roots[0]["direct_chunk_count"] == 0
            assert roots[0]["total_chunk_count"] == 1
            assert roots[0]["past_question_count"] == 1
            assert roots[1]["total_chunk_count"] == 0
            assert roots[1]["past_question_count"] == 0

            # 6. PATCH exam scoring rules & language
            patch_res = await client_a.patch(
                f"/api/v1/exams/{exam_id}",
                json={
                    "language": "en-US",
                    "default_question_format": "true_false",
                    "wrong_answer_penalty": "0.50",
                    "board": None,
                },
            )
            assert patch_res.status_code == 200
            assert patch_res.json()["language"] == "en-US"
            assert patch_res.json()["default_question_format"] == "true_false"
            assert patch_res.json()["wrong_answer_penalty"] == "0.50"
            assert patch_res.json()["board"] is None

            # 7. DELETE exam cascades syllabus topics, documents, and simulations
            del_res = await client_a.delete(f"/api/v1/exams/{exam_id}")
            assert del_res.status_code == 204
            exam_ids.remove(exam_id)

            async with session_factory() as session:
                remaining_topics = list(
                    (
                        await session.scalars(
                            select(SyllabusTopic).where(SyllabusTopic.exam_id == exam_id)
                        )
                    ).all()
                )
                assert remaining_topics == []
    finally:
        await _cleanup(session_factory, exam_ids=exam_ids, stored_file_ids=stored_file_ids)


@pytest.mark.integration
async def test_syllabus_reparent_anti_cycle_depth_limit_and_atomic_reorder(
    pg_engine: AsyncEngine,
) -> None:
    session_factory = create_session_factory(pg_engine)
    db_url = str(pg_engine.url.render_as_string(hide_password=False))
    owner_id = uuid4()
    exam_ids: list[UUID] = []

    app = create_app(
        Settings(app_env="test", database_url=db_url, default_local_user_id=owner_id),
        enable_db=True,
        storage_service=InMemoryStorageService(),
    )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            exam_res = await client.post("/api/v1/exams", json={"name": "Syllabus Tree Exam"})
            assert exam_res.status_code == 201
            exam_id = UUID(exam_res.json()["id"])
            exam_ids.append(exam_id)

            # Create chain A (depth 0) -> B (depth 1) -> C (depth 2) and separate root D (depth 0)
            a_id = (
                await client.post(
                    f"/api/v1/exams/{exam_id}/syllabus/topics",
                    json={"title": "A"},
                )
            ).json()["id"]
            b_id = (
                await client.post(
                    f"/api/v1/exams/{exam_id}/syllabus/topics",
                    json={"parent_id": a_id, "title": "B"},
                )
            ).json()["id"]
            c_id = (
                await client.post(
                    f"/api/v1/exams/{exam_id}/syllabus/topics",
                    json={"parent_id": b_id, "title": "C"},
                )
            ).json()["id"]
            d_id = (
                await client.post(
                    f"/api/v1/exams/{exam_id}/syllabus/topics",
                    json={"title": "D"},
                )
            ).json()["id"]

            # 1. Moving A under its descendant C must fail with 400 invalid_state_transition
            cycle_res = await client.patch(
                f"/api/v1/exams/{exam_id}/syllabus/topics/{a_id}",
                json={"parent_id": c_id},
            )
            assert cycle_res.status_code == 400
            assert cycle_res.json()["error_code"] == "invalid_state_transition"

            # 2. Moving subtree A->B->C under D updates depths atomically (A=1, B=2, C=3)
            move_res = await client.patch(
                f"/api/v1/exams/{exam_id}/syllabus/topics/{a_id}",
                json={"parent_id": d_id, "title": "A Moved"},
            )
            assert move_res.status_code == 200
            assert move_res.json()["depth"] == 1
            assert move_res.json()["title"] == "A Moved"

            tree_after_move = (await client.get(f"/api/v1/exams/{exam_id}/syllabus")).json()
            assert len(tree_after_move) == 1
            node_d = tree_after_move[0]
            node_a = node_d["children"][0]
            node_b = node_a["children"][0]
            node_c = node_b["children"][0]
            assert (node_d["depth"], node_a["depth"], node_b["depth"], node_c["depth"]) == (
                0,
                1,
                2,
                3,
            )

            # 3. Build another branch down to depth 5, then attempt moving A->B->C (height 2) under
            #    depth 5 via reorder -> would push C to depth 8 > 6 and must fail atomically!
            deep_root_id = (
                await client.post(
                    f"/api/v1/exams/{exam_id}/syllabus/topics",
                    json={"title": "Deep 0"},
                )
            ).json()["id"]
            cursor = deep_root_id
            for lvl in range(1, 6):
                cursor = (
                    await client.post(
                        f"/api/v1/exams/{exam_id}/syllabus/topics",
                        json={"parent_id": cursor, "title": f"Deep {lvl}"},
                    )
                ).json()["id"]

            bad_reorder = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/reorder",
                json={
                    "items": [
                        {"topic_id": a_id, "parent_id": cursor, "order_index": 0},
                    ]
                },
            )
            assert bad_reorder.status_code == 400
            assert bad_reorder.json()["error_code"] == "invalid_state_transition"

            # 4. Valid batch reorder promoting A back to root at order_index 0 before D
            good_reorder = await client.post(
                f"/api/v1/exams/{exam_id}/syllabus/reorder",
                json={
                    "items": [
                        {"topic_id": a_id, "parent_id": None, "order_index": 0},
                        {"topic_id": d_id, "parent_id": None, "order_index": 1},
                        {"topic_id": deep_root_id, "parent_id": None, "order_index": 2},
                    ]
                },
            )
            assert good_reorder.status_code == 200
            reordered = good_reorder.json()
            assert [node["id"] for node in reordered] == [a_id, d_id, deep_root_id]
            assert reordered[0]["depth"] == 0
            assert reordered[0]["children"][0]["depth"] == 1
            assert reordered[0]["children"][0]["children"][0]["depth"] == 2

            # 5. Deleting root A cascades B and C while keeping D and Deep branch intact
            del_a = await client.delete(f"/api/v1/exams/{exam_id}/syllabus/topics/{a_id}")
            assert del_a.status_code == 204
            remaining = (await client.get(f"/api/v1/exams/{exam_id}/syllabus")).json()
            assert [node["id"] for node in remaining] == [d_id, deep_root_id]
    finally:
        await _cleanup(session_factory, exam_ids=exam_ids, stored_file_ids=[])
