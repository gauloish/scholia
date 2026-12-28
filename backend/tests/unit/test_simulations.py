from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from qdrant_client import QdrantClient
from tests.fakes.embeddings import FakeEmbeddingService
from tests.fakes.llm import FakeLLMGateway

from scholia.ai.agents.critic import CriticVerdict
from scholia.ai.agents.generator import (
    CitationDraft,
    GeneratedOptionDraft,
    GeneratedQuestionDraft,
)
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.core.config import Settings
from scholia.core.dependencies import get_simulation_service
from scholia.core.errors import BudgetExceededError, EmbeddingConfigMismatchError
from scholia.db.base import JobStatus, JobType, SimulationStatus, utc_now
from scholia.db.models.exam import Exam
from scholia.db.models.operations import Job
from scholia.db.models.simulation import (
    QuestionCitation,
    Simulation,
    SimulationAnswer,
    SimulationQuestion,
)
from scholia.db.session import get_db_session
from scholia.main import create_app
from scholia.modules.jobs.errors import JobExecutionError
from scholia.modules.jobs.repository import JobRepository
from scholia.modules.jobs.runner import JobContext
from scholia.modules.simulations.schemas import (
    SimulationAnswerPut,
    SimulationCreate,
)
from scholia.modules.simulations.scoring import (
    QuestionAnswerInput,
    score_simulation,
)
from scholia.modules.simulations.service import SimulationService
from scholia.modules.simulations.worker_handler import (
    _collect_descendants,
    build_generate_simulation_handler,
)

# ---------------------------------------------------------------------------
# 1. Deterministic Scoring Engine Unit Tests (01-product-requirements.md §3.2)
# ---------------------------------------------------------------------------


def test_score_multiple_choice_all_cases() -> None:
    q1, q2, q3, q4 = uuid4(), uuid4(), uuid4(), uuid4()
    summary = score_simulation(
        [
            QuestionAnswerInput(question_id=q1, correct_answer="A", selected_answer="a"),
            QuestionAnswerInput(question_id=q2, correct_answer="B", selected_answer="C"),
            QuestionAnswerInput(question_id=q3, correct_answer="D", selected_answer=None),
            QuestionAnswerInput(question_id=q4, correct_answer="E", selected_answer="  "),
        ],
        question_format="multiple_choice",
        wrong_answer_penalty=Decimal("1.00"),  # Ignored for multiple_choice
    )
    assert summary.correct_count == 1
    assert summary.wrong_count == 1
    assert summary.blank_count == 2
    assert summary.raw_score == Decimal("1.00")
    assert summary.net_score == Decimal("1.00")
    assert summary.percentage == Decimal("25.00")
    assert [g.is_correct for g in summary.graded_questions] == [True, False, None, None]
    assert [g.score_delta for g in summary.graded_questions] == [
        Decimal("1.00"),
        Decimal("0.00"),
        Decimal("0.00"),
        Decimal("0.00"),
    ]


def test_score_true_false_cebraspe_negative_raw_score_and_zero_net_floor() -> None:
    # 2 right (+2.00), 5 wrong (-5.00), 1 blank (0.00) -> raw=-3.00, net=0.00, pct=25.00%
    inputs = [
        QuestionAnswerInput(question_id=uuid4(), correct_answer="TRUE", selected_answer="TRUE"),
        QuestionAnswerInput(question_id=uuid4(), correct_answer="FALSE", selected_answer="false"),
        QuestionAnswerInput(question_id=uuid4(), correct_answer="TRUE", selected_answer="FALSE"),
        QuestionAnswerInput(question_id=uuid4(), correct_answer="TRUE", selected_answer="FALSE"),
        QuestionAnswerInput(question_id=uuid4(), correct_answer="FALSE", selected_answer="TRUE"),
        QuestionAnswerInput(question_id=uuid4(), correct_answer="FALSE", selected_answer="TRUE"),
        QuestionAnswerInput(question_id=uuid4(), correct_answer="TRUE", selected_answer="FALSE"),
        QuestionAnswerInput(question_id=uuid4(), correct_answer="TRUE", selected_answer=None),
    ]
    summary = score_simulation(
        inputs,
        question_format="true_false",
        wrong_answer_penalty=Decimal("1.00"),
    )
    assert summary.correct_count == 2
    assert summary.wrong_count == 5
    assert summary.blank_count == 1
    assert summary.raw_score == Decimal("-3.00")
    assert summary.net_score == Decimal("0.00")
    assert summary.percentage == Decimal("25.00")
    assert summary.graded_questions[2].score_delta == Decimal("-1.00")
    assert summary.graded_questions[7].is_correct is None
    assert summary.graded_questions[7].score_delta == Decimal("0.00")


def test_score_true_false_fractional_penalty_and_zero_penalty() -> None:
    q1, q2, q3 = uuid4(), uuid4(), uuid4()
    half_pen = score_simulation(
        [
            QuestionAnswerInput(question_id=q1, correct_answer="TRUE", selected_answer="TRUE"),
            QuestionAnswerInput(question_id=q2, correct_answer="TRUE", selected_answer="FALSE"),
            QuestionAnswerInput(question_id=q3, correct_answer="FALSE", selected_answer="FALSE"),
        ],
        question_format="true_false",
        wrong_answer_penalty=Decimal("0.50"),
    )
    assert half_pen.raw_score == Decimal("1.50")
    assert half_pen.net_score == Decimal("1.50")
    assert half_pen.percentage == Decimal("66.67")

    no_pen = score_simulation(
        [
            QuestionAnswerInput(question_id=q1, correct_answer="TRUE", selected_answer="FALSE"),
        ],
        question_format="true_false",
        wrong_answer_penalty=Decimal("0.00"),
    )
    assert no_pen.raw_score == Decimal("0.00")
    assert no_pen.net_score == Decimal("0.00")
    assert no_pen.percentage == Decimal("0.00")


def test_score_empty_and_negative_penalty_rejected() -> None:
    empty = score_simulation([], question_format="multiple_choice")
    assert empty.correct_count == 0
    assert empty.wrong_count == 0
    assert empty.blank_count == 0
    assert empty.raw_score == Decimal("0.00")
    assert empty.net_score == Decimal("0.00")
    assert empty.percentage == Decimal("0.00")

    with pytest.raises(ValueError, match="cannot be negative"):
        score_simulation(
            [],
            question_format="true_false",
            wrong_answer_penalty=Decimal("-0.50"),
        )


# ---------------------------------------------------------------------------
# 2. Fake Repositories & Service/Router Unit Tests
# ---------------------------------------------------------------------------


class _FakeSession:
    def __init__(self) -> None:
        self.flushed = 0
        self.committed = 0

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        self.committed += 1


class _FakeExamRepo:
    def __init__(self, exams: dict[UUID, Exam]) -> None:
        self.exams = exams

    async def get_by_id(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> Exam | None:
        exam = self.exams.get(exam_id)
        if exam is None or exam.owner_id != owner_id:
            return None
        return exam


class _FakeJobRepo:
    def __init__(self) -> None:
        self.jobs: dict[UUID, Job] = {}

    async def create_job(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID | None,
        job_type: JobType,
        payload_json: dict[str, Any],
        max_attempts: int = 3,
        stage_code: str = "queued",
        stage_message: str | None = None,
    ) -> Job:
        now = utc_now()
        job = Job(
            id=uuid4(),
            owner_id=owner_id,
            exam_id=exam_id,
            job_type=job_type.value,
            status=JobStatus.PENDING.value,
            priority=0,
            progress_current=0,
            progress_total=0,
            stage_code=stage_code,
            stage_message=stage_message,
            payload_json=dict(payload_json),
            attempts=0,
            max_attempts=max_attempts,
            next_run_at=now,
            cancel_requested=False,
            created_at=now,
            updated_at=now,
        )
        self.jobs[job.id] = job
        return job


class _FakeSimulationRepo:
    def __init__(self) -> None:
        self.simulations: dict[UUID, Simulation] = {}
        self.questions: dict[UUID, list[SimulationQuestion]] = {}
        self.citations: dict[UUID, list[QuestionCitation]] = {}
        self.answers: dict[tuple[UUID, UUID], SimulationAnswer] = {}
        self.missing_topics: list[UUID] = []
        self.uncovered_topics: list[UUID] = []

    async def list_simulations(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Simulation], int]:
        items = [
            s for s in self.simulations.values() if s.owner_id == owner_id and s.exam_id == exam_id
        ]
        items.sort(key=lambda s: s.created_at, reverse=True)
        start = (page - 1) * page_size
        return items[start : start + page_size], len(items)

    async def get_simulation(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        simulation_id: UUID,
        for_update: bool = False,
    ) -> Simulation | None:
        _ = for_update
        sim = self.simulations.get(simulation_id)
        if sim is None or sim.owner_id != owner_id:
            return None
        return sim

    async def validate_topic_bibliography_coverage(
        self,
        _session: Any,
        *,
        exam_id: UUID,
        topic_ids: list[UUID],
    ) -> tuple[list[UUID], list[UUID]]:
        _ = (exam_id, topic_ids)
        return list(self.missing_topics), list(self.uncovered_topics)

    async def create_simulation(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID,
        job_id: UUID,
        title: str,
        question_format: str,
        options_count: int,
        wrong_answer_penalty: Decimal,
        allow_blank: bool,
        requested_question_count: int,
        difficulty: str,
        use_past_exam_style: bool,
        selected_topic_ids: list[UUID],
        time_limit_minutes: int | None,
    ) -> Simulation:
        now = utc_now()
        sim = Simulation(
            id=uuid4(),
            owner_id=owner_id,
            exam_id=exam_id,
            job_id=job_id,
            title=title.strip(),
            status=SimulationStatus.GENERATING.value,
            question_format=question_format,
            options_count=options_count,
            wrong_answer_penalty=wrong_answer_penalty,
            allow_blank=allow_blank,
            requested_question_count=requested_question_count,
            difficulty=difficulty,
            use_past_exam_style=use_past_exam_style,
            selected_topic_ids=[str(tid) for tid in selected_topic_ids],
            time_limit_minutes=time_limit_minutes,
            created_at=now,
            updated_at=now,
        )
        self.simulations[sim.id] = sim
        self.questions[sim.id] = []
        return sim

    async def list_questions(
        self,
        _session: Any,
        *,
        simulation_id: UUID,
    ) -> list[SimulationQuestion]:
        return list(self.questions.get(simulation_id, []))

    async def get_question(
        self,
        _session: Any,
        *,
        simulation_id: UUID,
        question_id: UUID,
    ) -> SimulationQuestion | None:
        for q in self.questions.get(simulation_id, []):
            if q.id == question_id:
                return q
        return None

    async def list_answers_by_question(
        self,
        _session: Any,
        *,
        simulation_id: UUID,
    ) -> dict[UUID, SimulationAnswer]:
        return {qid: ans for (sid, qid), ans in self.answers.items() if sid == simulation_id}

    async def list_citations_by_question(
        self,
        _session: Any,
        *,
        question_ids: list[UUID],
    ) -> dict[UUID, list[QuestionCitation]]:
        return {qid: list(self.citations.get(qid, [])) for qid in question_ids}

    async def upsert_answer(
        self,
        _session: Any,
        *,
        simulation_id: UUID,
        question_id: UUID,
        selected_answer: str | None,
        flagged_for_review: bool,
        is_correct: bool | None = None,
        score_delta: Decimal | None = None,
    ) -> SimulationAnswer:
        key = (simulation_id, question_id)
        existing = self.answers.get(key)
        now = utc_now()
        if existing is None:
            ans = SimulationAnswer(
                id=uuid4(),
                simulation_id=simulation_id,
                simulation_question_id=question_id,
                selected_answer=selected_answer,
                flagged_for_review=flagged_for_review,
                is_correct=is_correct,
                score_delta=score_delta,
                answered_at=now,
            )
            self.answers[key] = ans
            return ans
        existing.selected_answer = selected_answer
        existing.flagged_for_review = flagged_for_review
        existing.is_correct = is_correct
        existing.score_delta = score_delta
        existing.answered_at = now
        return existing

    async def delete_simulation(
        self,
        _session: Any,
        *,
        simulation: Simulation,
    ) -> None:
        self.simulations.pop(simulation.id, None)
        self.questions.pop(simulation.id, None)


class _BlockingBudgetGuard:
    async def enforce_budget(self, _session: Any, *, owner_id: UUID) -> None:
        _ = owner_id
        raise BudgetExceededError("Daily AI spend cap of $5.00 reached.")


class _MismatchEmbeddingGuard:
    async def assert_aligned(self, _session: Any, _settings: Settings) -> None:
        raise EmbeddingConfigMismatchError("Embedding model changed.")


def _build_test_app(
    *,
    owner_id: UUID,
    service: SimulationService,
    fake_session: _FakeSession,
) -> FastAPI:
    app = create_app(
        Settings(app_env="test", default_local_user_id=owner_id),
        enable_db=False,
    )

    async def _override_session() -> Any:
        yield fake_session

    app.dependency_overrides[get_db_session] = _override_session
    app.dependency_overrides[get_simulation_service] = lambda: service
    return app


def _seed_question_and_citation(
    sim_repo: _FakeSimulationRepo,
    *,
    sim_id: UUID,
    order_index: int = 0,
    question_type: str = "multiple_choice",
    correct_answer: str = "A",
    chunk_id: UUID | None = None,
) -> SimulationQuestion:
    q_id = uuid4()
    options = (
        [
            {"label": "TRUE", "text": "Certo", "explanation": "Explicação secreta TRUE."},
            {"label": "FALSE", "text": "Errado", "explanation": "Explicação secreta FALSE."},
        ]
        if question_type == "true_false"
        else [
            {"label": "A", "text": "Correta", "explanation": "Explicação secreta A."},
            {"label": "B", "text": "Errada B", "explanation": "Explicação secreta B."},
            {"label": "C", "text": "Errada C", "explanation": "Explicação secreta C."},
            {"label": "D", "text": "Errada D", "explanation": "Explicação secreta D."},
        ]
    )
    q = SimulationQuestion(
        id=q_id,
        simulation_id=sim_id,
        topic_id=uuid4(),
        topic_title_snapshot="Responsabilidade Civil do Estado",
        order_index=order_index,
        question_type=question_type,
        difficulty="medium",
        stem=f"Enunciado da questão {order_index + 1} sobre Art. 37, § 6º da CF/88.",
        options_json=options,
        correct_answer=correct_answer,
        general_scholium="Escólio doutrinário secreto que nunca pode vazar antes do submit.",
        refinement_rounds=1,
        created_at=utc_now(),
    )
    sim_repo.questions.setdefault(sim_id, []).append(q)
    sim_repo.citations[q_id] = [
        QuestionCitation(
            id=uuid4(),
            simulation_question_id=q_id,
            chunk_id=chunk_id,
            option_label="GENERAL",
            quoted_excerpt="responsabilidade civil objetiva das pessoas jurídicas",
            work_title_snapshot="Direito Administrativo",
            author_snapshot="Maria Sylvia",
            chapter_snapshot="Capítulo 4",
            section_snapshot="4.1",
            page_start_snapshot=42,
            page_end_snapshot=43,
            created_at=utc_now(),
        )
    ]
    return q


async def test_simulations_router_full_lifecycle_player_no_leak_and_immutability() -> None:
    owner_id = uuid4()
    exam_id = uuid4()
    topic_id = uuid4()
    now = utc_now()
    exam = Exam(
        id=exam_id,
        owner_id=owner_id,
        name="TRF-1 Analista",
        default_question_format="multiple_choice",
        options_count=4,
        wrong_answer_penalty=Decimal("0.00"),
        allow_blank=True,
        created_at=now,
        updated_at=now,
    )
    sim_repo = _FakeSimulationRepo()
    job_repo = _FakeJobRepo()
    service = SimulationService(
        simulation_repository=sim_repo,  # type: ignore[arg-type]
        exam_repository=_FakeExamRepo({exam_id: exam}),  # type: ignore[arg-type]
        job_repository=job_repo,  # type: ignore[arg-type]
    )
    app = _build_test_app(owner_id=owner_id, service=service, fake_session=_FakeSession())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. Create simulation -> 202 Accepted
        create_res = await client.post(
            f"/api/v1/exams/{exam_id}/simulations",
            json={
                "title": "Simulado Constitucional #1",
                "topic_ids": [str(topic_id)],
                "question_count": 2,
                "difficulty": "mixed",
                "time_limit_minutes": 30,
            },
        )
        assert create_res.status_code == 202
        body = create_res.json()
        sim_id = UUID(body["simulation"]["id"])
        assert body["simulation"]["status"] == "generating"
        assert body["simulation"]["question_format"] == "multiple_choice"
        assert body["job"]["job_type"] == "generate_simulation"
        assert body["job"]["payload_json"]["simulation_id"] == str(sim_id)

        # 2. List simulations
        list_res = await client.get(f"/api/v1/exams/{exam_id}/simulations")
        assert list_res.status_code == 200
        assert list_res.json()["total"] == 1

        # 3. Cannot start while generating
        bad_start = await client.post(f"/api/v1/simulations/{sim_id}/start")
        assert bad_start.status_code == 400
        assert bad_start.json()["error_code"] == "invalid_state_transition"

        # Simulate worker completion -> ready with 2 questions
        sim = sim_repo.simulations[sim_id]
        sim.status = SimulationStatus.READY.value
        chunk_id = uuid4()
        q1 = _seed_question_and_citation(
            sim_repo, sim_id=sim_id, order_index=0, correct_answer="A", chunk_id=chunk_id
        )
        q2 = _seed_question_and_citation(
            sim_repo, sim_id=sim_id, order_index=1, correct_answer="B", chunk_id=None
        )

        # 4. GET while ready -> player projection, ZERO key/scholium leakage
        ready_res = await client.get(f"/api/v1/simulations/{sim_id}")
        assert ready_res.status_code == 200
        ready_json = ready_res.json()
        assert ready_json["projection"] == "player"
        for q_payload in ready_json["questions"]:
            assert "correct_answer" not in q_payload
            assert "general_scholium" not in q_payload
            assert "citations" not in q_payload
            for opt in q_payload["options"]:
                assert "explanation" not in opt

        # Cannot save answer before starting
        early_put = await client.put(
            f"/api/v1/simulations/{sim_id}/answers/{q1.id}",
            json={"selected_answer": "A", "flagged_for_review": False},
        )
        assert early_put.status_code == 400

        # 5. Start simulation (ready -> in_progress)
        start_res = await client.post(f"/api/v1/simulations/{sim_id}/start")
        assert start_res.status_code == 200
        assert start_res.json()["status"] == "in_progress"
        assert start_res.json()["started_at"] is not None
        sim.started_at = utc_now() - timedelta(seconds=45)

        # Invalid option 'E' for 4-option multiple_choice rejected
        bad_choice = await client.put(
            f"/api/v1/simulations/{sim_id}/answers/{q1.id}",
            json={"selected_answer": "E", "flagged_for_review": False},
        )
        assert bad_choice.status_code == 400

        # Missing question returns 404
        missing_q = await client.put(
            f"/api/v1/simulations/{sim_id}/answers/{uuid4()}",
            json={"selected_answer": "A", "flagged_for_review": False},
        )
        assert missing_q.status_code == 404

        # 6. Idempotent autosave on q1 (B -> A with flag) and leave q2 blank
        put1 = await client.put(
            f"/api/v1/simulations/{sim_id}/answers/{q1.id}",
            json={"selected_answer": "B", "flagged_for_review": True},
        )
        assert put1.status_code == 200
        assert put1.json()["selected_answer"] == "B"
        assert put1.json()["flagged_for_review"] is True

        put2 = await client.put(
            f"/api/v1/simulations/{sim_id}/answers/{q1.id}",
            json={"selected_answer": "A", "flagged_for_review": False},
        )
        assert put2.status_code == 200
        assert put2.json()["selected_answer"] == "A"
        assert put2.json()["flagged_for_review"] is False

        # GET while in_progress still masks answer keys and scholia
        prog_res = await client.get(f"/api/v1/simulations/{sim_id}")
        assert prog_res.status_code == 200
        assert prog_res.json()["projection"] == "player"
        assert prog_res.json()["questions"][0]["selected_answer"] == "A"
        assert "correct_answer" not in prog_res.json()["questions"][0]

        # 7. Submit simulation (in_progress -> completed)
        submit_res = await client.post(f"/api/v1/simulations/{sim_id}/submit")
        assert submit_res.status_code == 200
        review = submit_res.json()
        assert review["projection"] == "review"
        assert review["status"] == "completed"
        assert review["correct_count"] == 1
        assert review["wrong_count"] == 0
        assert review["blank_count"] == 1
        assert Decimal(review["net_score"]) == Decimal("1.00")
        assert Decimal(review["percentage"]) == Decimal("50.00")
        assert review["elapsed_seconds"] >= 45
        assert review["questions"][0]["correct_answer"] == "A"
        assert review["questions"][0]["citations"][0]["source_available"] is True
        assert review["questions"][1]["citations"][0]["source_available"] is False
        assert review["questions"][1]["citations"][0]["work_title"] == "Direito Administrativo"

        # GET after completion returns full review projection
        after_res = await client.get(f"/api/v1/simulations/{sim_id}")
        assert after_res.status_code == 200
        assert after_res.json()["projection"] == "review"
        assert after_res.json()["questions"][0]["general_scholium"].startswith("Escólio")

        # 8. Post-submission immutability: PUT answer and second POST submit rejected
        imm_put = await client.put(
            f"/api/v1/simulations/{sim_id}/answers/{q2.id}",
            json={"selected_answer": "B", "flagged_for_review": False},
        )
        assert imm_put.status_code == 400
        imm_sub = await client.post(f"/api/v1/simulations/{sim_id}/submit")
        assert imm_sub.status_code == 400

        # 9. Delete simulation -> 204 and then 404
        del_res = await client.delete(f"/api/v1/simulations/{sim_id}")
        assert del_res.status_code == 204
        gone_res = await client.get(f"/api/v1/simulations/{sim_id}")
        assert gone_res.status_code == 404


async def test_simulation_prevalidation_errors_and_allow_blank_false() -> None:
    owner_id = uuid4()
    exam_id = uuid4()
    topic_a, topic_b = uuid4(), uuid4()
    now = utc_now()
    exam = Exam(
        id=exam_id,
        owner_id=owner_id,
        name="Cebraspe PF",
        default_question_format="true_false",
        options_count=4,
        wrong_answer_penalty=Decimal("1.00"),
        allow_blank=False,
        created_at=now,
        updated_at=now,
    )
    sim_repo = _FakeSimulationRepo()
    job_repo = _FakeJobRepo()
    fake_session = _FakeSession()

    # 503 embedding_config_mismatch
    svc_mismatch = SimulationService(
        simulation_repository=sim_repo,  # type: ignore[arg-type]
        exam_repository=_FakeExamRepo({exam_id: exam}),  # type: ignore[arg-type]
        job_repository=job_repo,  # type: ignore[arg-type]
        embedding_guard=_MismatchEmbeddingGuard(),  # type: ignore[arg-type]
        settings=Settings(app_env="test"),
    )
    app_mismatch = _build_test_app(
        owner_id=owner_id, service=svc_mismatch, fake_session=fake_session
    )
    async with AsyncClient(
        transport=ASGITransport(app=app_mismatch), base_url="http://test"
    ) as client:
        res_503 = await client.post(
            f"/api/v1/exams/{exam_id}/simulations",
            json={"title": "Sim 503", "topic_ids": [str(topic_a)], "question_count": 3},
        )
        assert res_503.status_code == 503
        assert res_503.json()["error_code"] == "embedding_config_mismatch"

    # 422 insufficient_bibliography + 404 missing topics + 429 budget_exceeded
    svc_budget = SimulationService(
        simulation_repository=sim_repo,  # type: ignore[arg-type]
        exam_repository=_FakeExamRepo({exam_id: exam}),  # type: ignore[arg-type]
        job_repository=job_repo,  # type: ignore[arg-type]
        budget_guard=_BlockingBudgetGuard(),  # type: ignore[arg-type]
    )
    app = _build_test_app(owner_id=owner_id, service=svc_budget, fake_session=fake_session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Missing exam -> 404
        res_no_exam = await client.get(f"/api/v1/exams/{uuid4()}/simulations")
        assert res_no_exam.status_code == 404

        # Missing topics -> 404
        sim_repo.missing_topics = [topic_b]
        res_missing = await client.post(
            f"/api/v1/exams/{exam_id}/simulations",
            json={"title": "Sim Missing", "topic_ids": [str(topic_b)], "question_count": 2},
        )
        assert res_missing.status_code == 404
        assert res_missing.json()["meta"]["missing_topic_ids"] == [str(topic_b)]
        sim_repo.missing_topics = []

        # Uncovered topics -> 422 insufficient_bibliography
        sim_repo.uncovered_topics = [topic_a]
        res_422 = await client.post(
            f"/api/v1/exams/{exam_id}/simulations",
            json={"title": "Sim Uncovered", "topic_ids": [str(topic_a)], "question_count": 2},
        )
        assert res_422.status_code == 422
        assert res_422.json()["error_code"] == "insufficient_bibliography"
        assert res_422.json()["meta"]["uncovered_topic_ids"] == [str(topic_a)]
        assert len(job_repo.jobs) == 0
        sim_repo.uncovered_topics = []

        # Budget exceeded -> 429 budget_exceeded
        res_429 = await client.post(
            f"/api/v1/exams/{exam_id}/simulations",
            json={"title": "Sim Budget", "topic_ids": [str(topic_a)], "question_count": 2},
        )
        assert res_429.status_code == 429
        assert res_429.json()["error_code"] == "budget_exceeded"
        assert len(job_repo.jobs) == 0

    # Test allow_blank=False and true_false choice validation
    svc_ok = SimulationService(
        simulation_repository=sim_repo,  # type: ignore[arg-type]
        exam_repository=_FakeExamRepo({exam_id: exam}),  # type: ignore[arg-type]
        job_repository=job_repo,  # type: ignore[arg-type]
    )
    created = await svc_ok.create_simulation(
        fake_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
        data=SimulationCreate(title="Cebraspe TF", topic_ids=[topic_a], question_count=1),
    )
    sim_id = created.simulation.id
    sim_repo.simulations[sim_id].status = SimulationStatus.IN_PROGRESS.value
    sim_repo.simulations[sim_id].started_at = utc_now()
    q_tf = _seed_question_and_citation(
        sim_repo,
        sim_id=sim_id,
        question_type="true_false",
        correct_answer="TRUE",
        chunk_id=uuid4(),
    )

    # Answer "A" rejected on true_false simulation
    with pytest.raises(Exception, match="true_false"):
        await svc_ok.save_answer(
            fake_session,  # type: ignore[arg-type]
            owner_id=owner_id,
            simulation_id=sim_id,
            question_id=q_tf.id,
            data=SimulationAnswerPut(selected_answer="A"),
        )

    # Submitting with blank when allow_blank=False raises 400 with unanswered numbers
    with pytest.raises(Exception, match="Blank answers are disabled") as exc_info:
        await svc_ok.submit_simulation(
            fake_session,  # type: ignore[arg-type]
            owner_id=owner_id,
            simulation_id=sim_id,
        )
    assert exc_info.value.meta["unanswered_question_numbers"] == [1]  # type: ignore[attr-defined]

    # Save valid FALSE answer -> Cebraspe penalty yields raw=-1.00, net=0.00
    await svc_ok.save_answer(
        fake_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        simulation_id=sim_id,
        question_id=q_tf.id,
        data=SimulationAnswerPut(selected_answer="FALSE"),
    )
    review = await svc_ok.submit_simulation(
        fake_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        simulation_id=sim_id,
    )
    assert review.raw_score == Decimal("-1.00")
    assert review.net_score == Decimal("0.00")
    assert review.wrong_count == 1


# ---------------------------------------------------------------------------
# 3. Worker Handler Unit Edge Cases
# ---------------------------------------------------------------------------


async def test_worker_handler_descendants_and_invalid_payloads() -> None:
    root, c1, c2, g1 = uuid4(), uuid4(), uuid4(), uuid4()
    desc = _collect_descendants(
        root,
        {
            None: [root],
            root: [c1, c2],
            c1: [g1],
            g1: [c1],  # Cycle guard
        },
    )
    assert desc == [c1, c2, g1]

    handler = build_generate_simulation_handler(
        vector_store=QdrantVectorStore(client=QdrantClient(":memory:")),
        embedding_service=FakeEmbeddingService(dimensions=64),
        llm_gateway=FakeLLMGateway(),
    )

    now = utc_now()
    missing_job = Job(
        id=uuid4(),
        owner_id=uuid4(),
        job_type=JobType.GENERATE_SIMULATION.value,
        status=JobStatus.PROCESSING.value,
        payload_json={},
        created_at=now,
        updated_at=now,
    )
    ctx_missing = JobContext(
        job=missing_job,
        session_factory=None,  # type: ignore[arg-type]
        repository=JobRepository(),
        worker_id="worker-unit-test",
        settings=Settings(app_env="test"),
    )
    with pytest.raises(JobExecutionError, match="missing required 'simulation_id'"):
        await handler(ctx_missing)

    bad_uuid_job = Job(
        id=uuid4(),
        owner_id=uuid4(),
        job_type=JobType.GENERATE_SIMULATION.value,
        status=JobStatus.PROCESSING.value,
        payload_json={"simulation_id": "not-a-uuid"},
        created_at=now,
        updated_at=now,
    )
    ctx_bad_uuid = JobContext(
        job=bad_uuid_job,
        session_factory=None,  # type: ignore[arg-type]
        repository=JobRepository(),
        worker_id="worker-unit-test",
        settings=Settings(app_env="test"),
    )
    with pytest.raises(JobExecutionError, match="invalid 'simulation_id'"):
        await handler(ctx_bad_uuid)

    # Confirm draft helper classes import cleanly for smoke parity
    _ = (GeneratedQuestionDraft, GeneratedOptionDraft, CitationDraft, CriticVerdict)
