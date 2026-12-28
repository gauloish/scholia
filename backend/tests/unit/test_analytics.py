from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from scholia.core.config import Settings
from scholia.core.dependencies import get_analytics_service
from scholia.db.base import utc_now
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.session import get_db_session
from scholia.main import create_app
from scholia.modules.analytics.repository import ExamPerformanceSnapshot, LLMUsageSnapshot
from scholia.modules.analytics.rollup import (
    RawUsageBucketRow,
    TopicPerformanceCounts,
    build_topic_performance_tree,
    build_usage_bucket,
    compute_accuracy_percentage,
    compute_budget_utilization_percentage,
    compute_rate_percentage,
)
from scholia.modules.analytics.service import AnalyticsService

# ---------------------------------------------------------------------------
# 1. Pure Rollup & Percentage Unit Tests
# ---------------------------------------------------------------------------


def test_percentage_and_usage_bucket_helpers() -> None:
    assert compute_accuracy_percentage(0, 0) is None
    assert compute_accuracy_percentage(2, 3) == Decimal("66.67")
    assert compute_accuracy_percentage(3, 5) == Decimal("60.00")

    assert compute_rate_percentage(0, 0) == Decimal("0.00")
    assert compute_rate_percentage(1, 4) == Decimal("25.00")
    assert compute_rate_percentage(3, 3) == Decimal("100.00")

    assert compute_budget_utilization_percentage(Decimal("1.00"), Decimal("0.00")) == Decimal(
        "0.00"
    )
    assert compute_budget_utilization_percentage(Decimal("1.25"), Decimal("5.00")) == Decimal(
        "25.00"
    )
    assert compute_budget_utilization_percentage(Decimal("6.00"), Decimal("5.00")) == Decimal(
        "120.00"
    )

    bucket = build_usage_bucket(
        RawUsageBucketRow(
            key="question_generator",
            label="question_generator",
            call_count=4,
            cached_call_count=1,
            prompt_tokens=1200,
            completion_tokens=300,
            estimated_cost_usd=Decimal("0.1234567"),
        )
    )
    assert bucket.total_tokens == 1500
    assert bucket.cache_hit_rate_percentage == Decimal("25.00")
    assert bucket.estimated_cost_usd == Decimal("0.123457")


def test_build_topic_performance_tree_three_levels_and_deduplicated_chunks() -> None:
    assert build_topic_performance_tree(
        [],
        direct_chunk_ids_by_topic={},
        direct_past_question_ids_by_topic={},
        direct_stats_by_topic={},
    ) == ([], [])

    exam_id = uuid4()
    now = utc_now()
    root_id, mid_id, leaf_a_id, leaf_b_id, empty_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    topics = [
        SyllabusTopic(
            id=root_id,
            exam_id=exam_id,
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
            exam_id=exam_id,
            parent_id=root_id,
            code="1.1",
            title="Responsabilidade",
            order_index=0,
            depth=1,
            created_at=now,
            updated_at=now,
        ),
        SyllabusTopic(
            id=leaf_a_id,
            exam_id=exam_id,
            parent_id=mid_id,
            code="1.1.1",
            title="Objetiva",
            order_index=0,
            depth=2,
            created_at=now,
            updated_at=now,
        ),
        SyllabusTopic(
            id=leaf_b_id,
            exam_id=exam_id,
            parent_id=mid_id,
            code="1.1.2",
            title="Regresso",
            order_index=1,
            depth=2,
            created_at=now,
            updated_at=now,
        ),
        SyllabusTopic(
            id=empty_id,
            exam_id=exam_id,
            parent_id=None,
            code="2",
            title="Sem Questões",
            order_index=1,
            depth=0,
            created_at=now,
            updated_at=now,
        ),
    ]

    shared_chunk = uuid4()
    c_a, c_b = uuid4(), uuid4()
    pq_shared = uuid4()

    direct_stats = {
        mid_id: TopicPerformanceCounts(correct_count=1, wrong_count=0, blank_count=0),
        leaf_a_id: TopicPerformanceCounts(correct_count=2, wrong_count=1, blank_count=0),
        leaf_b_id: TopicPerformanceCounts(correct_count=0, wrong_count=1, blank_count=1),
    }

    roots, critical_ids = build_topic_performance_tree(
        topics,
        direct_chunk_ids_by_topic={
            leaf_a_id: {shared_chunk, c_a},
            leaf_b_id: {shared_chunk, c_b},
        },
        direct_past_question_ids_by_topic={
            leaf_a_id: {pq_shared},
            leaf_b_id: {pq_shared},
        },
        direct_stats_by_topic=direct_stats,
    )

    assert len(roots) == 2
    root_node, empty_node = roots

    # Empty topic has None accuracy and is NOT flagged as critical gap
    assert empty_node.total_questions == 0
    assert empty_node.accuracy_percentage is None
    assert empty_node.is_critical_gap is False

    # Root rolls up all 6 questions (3 correct, 2 wrong, 1 blank -> 50.00%, critical)
    assert root_node.direct_total_questions == 0
    assert root_node.direct_accuracy_percentage is None
    assert root_node.total_questions == 6
    assert root_node.answered_count == 5
    assert root_node.correct_count == 3
    assert root_node.wrong_count == 2
    assert root_node.blank_count == 1
    assert root_node.accuracy_percentage == Decimal("50.00")
    assert root_node.is_critical_gap is True
    assert root_node.total_chunk_count == 3  # shared_chunk deduplicated!
    assert root_node.past_question_count == 1

    mid_node = root_node.children[0]
    assert mid_node.direct_total_questions == 1
    assert mid_node.direct_accuracy_percentage == Decimal("100.00")
    assert mid_node.total_questions == 6
    assert mid_node.accuracy_percentage == Decimal("50.00")
    assert mid_node.is_critical_gap is True

    leaf_a, leaf_b = mid_node.children
    assert leaf_a.accuracy_percentage == Decimal("66.67")
    assert leaf_a.is_critical_gap is False
    assert leaf_b.accuracy_percentage == Decimal("0.00")
    assert leaf_b.is_critical_gap is True

    assert critical_ids == [root_id, mid_id, leaf_b_id]


# ---------------------------------------------------------------------------
# 2. Fake Repositories & Router/Service Unit Tests
# ---------------------------------------------------------------------------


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


class _FakeSyllabusRepo:
    def __init__(
        self,
        topics: list[SyllabusTopic],
        chunk_map: dict[UUID, set[UUID]],
        pq_map: dict[UUID, set[UUID]],
    ) -> None:
        self.topics = topics
        self.chunk_map = chunk_map
        self.pq_map = pq_map

    async def list_topics_for_exam(self, _session: Any, *, exam_id: UUID) -> list[SyllabusTopic]:
        _ = exam_id
        return list(self.topics)

    async def get_direct_coverage_maps(
        self,
        _session: Any,
        *,
        exam_id: UUID,
    ) -> tuple[dict[UUID, set[UUID]], dict[UUID, set[UUID]]]:
        _ = exam_id
        return dict(self.chunk_map), dict(self.pq_map)


class _FakeAnalyticsRepo:
    def __init__(
        self,
        *,
        perf_snapshot: ExamPerformanceSnapshot,
        usage_snapshot: LLMUsageSnapshot,
    ) -> None:
        self.perf_snapshot = perf_snapshot
        self.usage_snapshot = usage_snapshot

    async def get_exam_topic_performance(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> ExamPerformanceSnapshot:
        _ = (owner_id, exam_id)
        return self.perf_snapshot

    async def get_llm_usage_summary(
        self,
        _session: Any,
        *,
        owner_id: UUID,
        exam_id: UUID | None = None,
        days: int = 30,
    ) -> LLMUsageSnapshot:
        _ = (owner_id, exam_id, days)
        return self.usage_snapshot


def _build_test_app(*, owner_id: UUID, service: AnalyticsService) -> FastAPI:
    app = create_app(
        Settings(
            app_env="test",
            default_local_user_id=owner_id,
            max_daily_cost_usd=Decimal("5.00"),
        ),
        enable_db=False,
    )

    async def _override_session() -> Any:
        yield object()

    app.dependency_overrides[get_db_session] = _override_session
    app.dependency_overrides[get_analytics_service] = lambda: service
    return app


async def test_analytics_router_topics_and_llm_usage_unit() -> None:
    owner_id = uuid4()
    exam_id = uuid4()
    topic_id = uuid4()
    now = utc_now()

    exam = Exam(id=exam_id, owner_id=owner_id, name="TCU Auditor", created_at=now, updated_at=now)
    topic = SyllabusTopic(
        id=topic_id,
        exam_id=exam_id,
        parent_id=None,
        code="1",
        title="Controle Externo",
        order_index=0,
        depth=0,
        created_at=now,
        updated_at=now,
    )

    perf_snapshot = ExamPerformanceSnapshot(
        completed_simulations_count=2,
        overall_counts=TopicPerformanceCounts(correct_count=2, wrong_count=3, blank_count=0),
        direct_stats_by_topic={
            topic_id: TopicPerformanceCounts(correct_count=2, wrong_count=3, blank_count=0)
        },
        rollup_stats_by_topic={
            topic_id: TopicPerformanceCounts(correct_count=2, wrong_count=3, blank_count=0)
        },
    )
    usage_snapshot = LLMUsageSnapshot(
        daily_spent_usd=Decimal("6.250000"),  # Overspent cap -> remaining floored at 0.000000
        period_call_count=4,
        period_cached_call_count=2,
        total_prompt_tokens=2000,
        total_completion_tokens=500,
        total_cost_usd=Decimal("7.500000"),
        by_exam=[
            RawUsageBucketRow(
                key=str(exam_id),
                label="TCU Auditor",
                call_count=4,
                cached_call_count=2,
                prompt_tokens=2000,
                completion_tokens=500,
                estimated_cost_usd=Decimal("7.500000"),
            )
        ],
        by_agent_role=[
            RawUsageBucketRow(
                key="question_generator",
                label="question_generator",
                call_count=4,
                cached_call_count=2,
                prompt_tokens=2000,
                completion_tokens=500,
                estimated_cost_usd=Decimal("7.500000"),
            )
        ],
        by_model=[
            RawUsageBucketRow(
                key="gemini/gemini-2.5-pro",
                label="gemini/gemini-2.5-pro",
                call_count=4,
                cached_call_count=2,
                prompt_tokens=2000,
                completion_tokens=500,
                estimated_cost_usd=Decimal("7.500000"),
            )
        ],
    )

    service = AnalyticsService(
        analytics_repository=_FakeAnalyticsRepo(  # type: ignore[arg-type]
            perf_snapshot=perf_snapshot,
            usage_snapshot=usage_snapshot,
        ),
        exam_repository=_FakeExamRepo({exam_id: exam}),  # type: ignore[arg-type]
        syllabus_repository=_FakeSyllabusRepo([topic], {topic_id: {uuid4()}}, {}),  # type: ignore[arg-type]
    )
    app = _build_test_app(owner_id=owner_id, service=service)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Topic analytics -> 200 OK
        res_topics = await client.get(f"/api/v1/exams/{exam_id}/analytics/topics")
        assert res_topics.status_code == 200
        t_body = res_topics.json()
        assert t_body["completed_simulations_count"] == 2
        assert t_body["total_questions_evaluated"] == 5
        assert Decimal(t_body["overall_accuracy_percentage"]) == Decimal("40.00")
        assert t_body["critical_topic_ids"] == [str(topic_id)]
        assert t_body["topics"][0]["is_critical_gap"] is True
        assert t_body["topics"][0]["direct_chunk_count"] == 1

        # Missing exam -> 404
        res_404 = await client.get(f"/api/v1/exams/{uuid4()}/analytics/topics")
        assert res_404.status_code == 404

        # LLM usage -> 200 OK
        res_usage = await client.get(
            "/api/v1/analytics/llm-usage",
            params={"exam_id": str(exam_id), "days": 14},
        )
        assert res_usage.status_code == 200
        u_body = res_usage.json()
        assert u_body["window_days"] == 14
        assert Decimal(u_body["daily_spent_usd"]) == Decimal("6.250000")
        assert Decimal(u_body["daily_cap_usd"]) == Decimal("5.000000")
        assert Decimal(u_body["daily_remaining_usd"]) == Decimal("0.000000")
        assert Decimal(u_body["daily_utilization_percentage"]) == Decimal("125.00")
        assert Decimal(u_body["cache_hit_rate_percentage"]) == Decimal("50.00")
        assert u_body["total_tokens"] == 2500
        assert u_body["by_exam"][0]["label"] == "TCU Auditor"

        # Unknown exam filter -> 404
        res_bad_exam = await client.get(
            "/api/v1/analytics/llm-usage",
            params={"exam_id": str(uuid4())},
        )
        assert res_bad_exam.status_code == 404

        # Out-of-range days -> 422
        res_bad_days = await client.get("/api/v1/analytics/llm-usage", params={"days": 0})
        assert res_bad_days.status_code == 422
