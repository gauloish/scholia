"""Application service orchestrating syllabus topic analytics and LLM usage reporting.

Implements ``RF-13`` and ``RF-14`` as specified in
``docs/specs/04-api-and-frontend-contract.md`` (Section 2.7).
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.llm.budget import ZERO_USD, quantize_usd
from scholia.core.errors import ResourceNotFoundError
from scholia.modules.analytics.repository import AnalyticsRepository
from scholia.modules.analytics.rollup import (
    build_topic_performance_tree,
    build_usage_bucket,
    compute_accuracy_percentage,
    compute_budget_utilization_percentage,
    compute_rate_percentage,
)
from scholia.modules.analytics.schemas import (
    CRITICAL_GAP_THRESHOLD_PERCENTAGE,
    ExamTopicAnalyticsResponse,
    LLMUsageAnalyticsResponse,
)
from scholia.modules.exams.repository import ExamRepository
from scholia.modules.syllabus.repository import SyllabusRepository


class AnalyticsService:
    """Domain service assembling topic performance trees and owner-scoped LLM cost summaries."""

    def __init__(
        self,
        *,
        analytics_repository: AnalyticsRepository | None = None,
        exam_repository: ExamRepository | None = None,
        syllabus_repository: SyllabusRepository | None = None,
    ) -> None:
        """Initialize ``AnalyticsService`` with repository dependencies.

        Args:
            analytics_repository (AnalyticsRepository | None, optional): Recursive SQL analytics
                repository override. Defaults to ``AnalyticsRepository()``.
            exam_repository (ExamRepository | None, optional): Exam ownership repository override.
                Defaults to ``ExamRepository()``.
            syllabus_repository (SyllabusRepository | None, optional): Syllabus hierarchy and
                coverage repository override. Defaults to ``SyllabusRepository()``.
        """
        self._analytics_repo = (
            analytics_repository if analytics_repository is not None else AnalyticsRepository()
        )
        self._exam_repo = exam_repository if exam_repository is not None else ExamRepository()
        self._syllabus_repo = (
            syllabus_repository if syllabus_repository is not None else SyllabusRepository()
        )

    async def get_exam_topic_analytics(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> ExamTopicAnalyticsResponse:
        """Return the exam's syllabus tree enriched with bibliographic coverage and accuracy rollup.

        Args:
            session (AsyncSession): Active async database session.
            owner_id (UUID): Authenticated or local owner identifier.
            exam_id (UUID): Owning exam UUID.

        Returns:
            ExamTopicAnalyticsResponse: Exam-wide totals, critical topic IDs (``< 60%``), and
                nested ``TopicPerformanceNode`` hierarchy.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        exam = await self._exam_repo.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

        topics = await self._syllabus_repo.list_topics_for_exam(session, exam_id=exam_id)
        chunk_map, pq_map = await self._syllabus_repo.get_direct_coverage_maps(
            session,
            exam_id=exam_id,
        )
        snapshot = await self._analytics_repo.get_exam_topic_performance(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
        )

        nodes, critical_topic_ids = build_topic_performance_tree(
            topics,
            direct_chunk_ids_by_topic=chunk_map,
            direct_past_question_ids_by_topic=pq_map,
            direct_stats_by_topic=snapshot.direct_stats_by_topic,
            rollup_stats_by_topic=snapshot.rollup_stats_by_topic,
            critical_threshold=CRITICAL_GAP_THRESHOLD_PERCENTAGE,
        )
        overall = snapshot.overall_counts

        return ExamTopicAnalyticsResponse(
            exam_id=exam_id,
            completed_simulations_count=snapshot.completed_simulations_count,
            total_questions_evaluated=overall.total_questions,
            overall_answered_count=overall.answered_count,
            overall_correct_count=overall.correct_count,
            overall_wrong_count=overall.wrong_count,
            overall_blank_count=overall.blank_count,
            overall_accuracy_percentage=compute_accuracy_percentage(
                overall.correct_count,
                overall.total_questions,
            ),
            critical_threshold_percentage=CRITICAL_GAP_THRESHOLD_PERCENTAGE,
            critical_topic_ids=critical_topic_ids,
            topics=nodes,
        )

    async def get_llm_usage_analytics(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        daily_cap_usd: Decimal,
        exam_id: UUID | None = None,
        days: int = 30,
    ) -> LLMUsageAnalyticsResponse:
        """Return owner-scoped UTC daily budget status and windowed LLM usage breakdowns.

        Args:
            session (AsyncSession): Active async database session.
            owner_id (UUID): Authenticated or local owner identifier.
            daily_cap_usd (Decimal): Configured ``MAX_DAILY_COST_USD`` cap.
            exam_id (UUID | None, optional): Optional exam filter for windowed metrics.
                Defaults to ``None``.
            days (int, optional): Lookback window in days (``1..365``). Defaults to ``30``.

        Returns:
            LLMUsageAnalyticsResponse: Daily UTC spend vs. cap, cache hit rate, token totals,
                and cost breakdowns by exam, ``agent_role``, and ``model``.

        Raises:
            ResourceNotFoundError: If ``exam_id`` is provided but does not exist for ``owner_id``.
        """
        if exam_id is not None:
            exam = await self._exam_repo.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
            if exam is None:
                raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

        cap = quantize_usd(daily_cap_usd)
        snapshot = await self._analytics_repo.get_llm_usage_summary(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            days=days,
        )
        remaining = max(ZERO_USD, quantize_usd(cap - snapshot.daily_spent_usd))
        utilization = compute_budget_utilization_percentage(snapshot.daily_spent_usd, cap)

        return LLMUsageAnalyticsResponse(
            window_days=days,
            exam_id=exam_id,
            daily_spent_usd=snapshot.daily_spent_usd,
            daily_cap_usd=cap,
            daily_remaining_usd=remaining,
            daily_utilization_percentage=utilization,
            period_call_count=snapshot.period_call_count,
            period_cached_call_count=snapshot.period_cached_call_count,
            cache_hit_rate_percentage=compute_rate_percentage(
                snapshot.period_cached_call_count,
                snapshot.period_call_count,
            ),
            total_prompt_tokens=snapshot.total_prompt_tokens,
            total_completion_tokens=snapshot.total_completion_tokens,
            total_tokens=snapshot.total_prompt_tokens + snapshot.total_completion_tokens,
            total_cost_usd=snapshot.total_cost_usd,
            by_exam=[build_usage_bucket(row) for row in snapshot.by_exam],
            by_agent_role=[build_usage_bucket(row) for row in snapshot.by_agent_role],
            by_model=[build_usage_bucket(row) for row in snapshot.by_model],
        )
