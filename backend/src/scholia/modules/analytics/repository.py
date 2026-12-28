"""PostgreSQL repository executing recursive topic rollups and LLM usage aggregations.

Implements ``RF-13`` and ``RF-14`` queries with strict ``owner_id`` isolation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Integer, and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.llm.budget import ZERO_USD, quantize_usd, utc_day_start
from scholia.db.base import SimulationStatus, utc_now
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.models.operations import LLMUsageLog
from scholia.db.models.simulation import Simulation, SimulationAnswer, SimulationQuestion
from scholia.modules.analytics.rollup import RawUsageBucketRow, TopicPerformanceCounts


@dataclass(frozen=True, slots=True)
class ExamPerformanceSnapshot:
    """Database snapshot returned by ``AnalyticsRepository.get_exam_topic_performance``.

    Attributes:
        completed_simulations_count (int): Distinct completed simulations for the exam.
        overall_counts (TopicPerformanceCounts): Overall counts across all completed questions
            in the exam (including questions whose ``topic_id`` is ``None``).
        direct_stats_by_topic (dict[UUID, TopicPerformanceCounts]): Direct answer counts keyed
            by ``syllabus_topics.id``.
        rollup_stats_by_topic (dict[UUID, TopicPerformanceCounts]): SQL recursive-CTE subtree
            rollup counts keyed by ``syllabus_topics.id``.
    """

    completed_simulations_count: int
    overall_counts: TopicPerformanceCounts
    direct_stats_by_topic: dict[UUID, TopicPerformanceCounts]
    rollup_stats_by_topic: dict[UUID, TopicPerformanceCounts]


@dataclass(frozen=True, slots=True)
class LLMUsageSnapshot:
    """Database snapshot returned by ``AnalyticsRepository.get_llm_usage_summary``.

    Attributes:
        daily_spent_usd (Decimal): Owner's cumulative UTC daily spend today.
        period_call_count (int): Total calls within the requested lookback window and filter.
        period_cached_call_count (int): Cached calls within the requested window and filter.
        total_prompt_tokens (int): Cumulative input tokens within the requested window.
        total_completion_tokens (int): Cumulative output tokens within the requested window.
        total_cost_usd (Decimal): Cumulative estimated USD spend within the requested window.
        by_exam (list[RawUsageBucketRow]): Breakdown grouped by exam.
        by_agent_role (list[RawUsageBucketRow]): Breakdown grouped by ``agent_role``.
        by_model (list[RawUsageBucketRow]): Breakdown grouped by provider ``model``.
    """

    daily_spent_usd: Decimal
    period_call_count: int
    period_cached_call_count: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cost_usd: Decimal
    by_exam: list[RawUsageBucketRow]
    by_agent_role: list[RawUsageBucketRow]
    by_model: list[RawUsageBucketRow]


class AnalyticsRepository:
    """SQLAlchemy repository for recursive syllabus performance rollups and LLM spend ledgers."""

    async def get_exam_topic_performance(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> ExamPerformanceSnapshot:
        """Execute a PostgreSQL ``WITH RECURSIVE`` query aggregating direct and rolled-up scores.

        Only ``simulations`` with ``status = 'completed'`` owned by ``owner_id`` contribute to
        analytics; ``generating``, ``ready``, ``in_progress``, and ``failed`` simulations are
        excluded.

        Args:
            session (AsyncSession): Active async PostgreSQL session.
            owner_id (UUID): Authenticated or local owner identifier.
            exam_id (UUID): Target exam UUID.

        Returns:
            ExamPerformanceSnapshot: Exam-level counts plus direct and recursive subtree stats
                for every topic in ``exam_id``.
        """
        completed_sims_raw = await session.scalar(
            select(func.count(Simulation.id)).where(
                Simulation.owner_id == owner_id,
                Simulation.exam_id == exam_id,
                Simulation.status == SimulationStatus.COMPLETED.value,
            )
        )
        completed_simulations_count = int(completed_sims_raw or 0)

        correct_expr = func.coalesce(
            func.sum(case((SimulationAnswer.is_correct.is_(True), 1), else_=0)),
            0,
        )
        wrong_expr = func.coalesce(
            func.sum(case((SimulationAnswer.is_correct.is_(False), 1), else_=0)),
            0,
        )
        blank_expr = func.coalesce(
            func.sum(case((SimulationAnswer.is_correct.is_(None), 1), else_=0)),
            0,
        )

        # Overall exam totals include completed questions even if their topic was later deleted.
        overall_row = (
            await session.execute(
                select(
                    correct_expr.label("correct_count"),
                    wrong_expr.label("wrong_count"),
                    blank_expr.label("blank_count"),
                )
                .select_from(SimulationQuestion)
                .join(Simulation, SimulationQuestion.simulation_id == Simulation.id)
                .outerjoin(
                    SimulationAnswer,
                    and_(
                        SimulationAnswer.simulation_id == Simulation.id,
                        SimulationAnswer.simulation_question_id == SimulationQuestion.id,
                    ),
                )
                .where(
                    Simulation.owner_id == owner_id,
                    Simulation.exam_id == exam_id,
                    Simulation.status == SimulationStatus.COMPLETED.value,
                )
            )
        ).one()
        overall_counts = TopicPerformanceCounts(
            correct_count=int(overall_row.correct_count or 0),
            wrong_count=int(overall_row.wrong_count or 0),
            blank_count=int(overall_row.blank_count or 0),
        )

        # Recursive CTE mapping every (ancestor_id, descendant_id) pair across syllabus_topics.
        topic_closure = (
            select(
                SyllabusTopic.id.label("ancestor_id"),
                SyllabusTopic.id.label("descendant_id"),
            )
            .where(SyllabusTopic.exam_id == exam_id)
            .cte(name="topic_closure", recursive=True)
        )
        topic_closure = topic_closure.union_all(
            select(
                topic_closure.c.ancestor_id,
                SyllabusTopic.id.label("descendant_id"),
            ).join(
                SyllabusTopic,
                and_(
                    SyllabusTopic.parent_id == topic_closure.c.descendant_id,
                    SyllabusTopic.exam_id == exam_id,
                ),
            )
        )

        direct_perf = (
            select(
                SimulationQuestion.topic_id.label("topic_id"),
                correct_expr.label("correct_count"),
                wrong_expr.label("wrong_count"),
                blank_expr.label("blank_count"),
            )
            .select_from(SimulationQuestion)
            .join(Simulation, SimulationQuestion.simulation_id == Simulation.id)
            .outerjoin(
                SimulationAnswer,
                and_(
                    SimulationAnswer.simulation_id == Simulation.id,
                    SimulationAnswer.simulation_question_id == SimulationQuestion.id,
                ),
            )
            .where(
                Simulation.owner_id == owner_id,
                Simulation.exam_id == exam_id,
                Simulation.status == SimulationStatus.COMPLETED.value,
                SimulationQuestion.topic_id.is_not(None),
            )
            .group_by(SimulationQuestion.topic_id)
            .cte(name="direct_perf")
        )

        rollup_rows = (
            await session.execute(
                select(
                    topic_closure.c.ancestor_id.label("topic_id"),
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    topic_closure.c.descendant_id == topic_closure.c.ancestor_id,
                                    direct_perf.c.correct_count,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("direct_correct"),
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    topic_closure.c.descendant_id == topic_closure.c.ancestor_id,
                                    direct_perf.c.wrong_count,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("direct_wrong"),
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    topic_closure.c.descendant_id == topic_closure.c.ancestor_id,
                                    direct_perf.c.blank_count,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("direct_blank"),
                    func.coalesce(func.sum(direct_perf.c.correct_count), 0).label("rollup_correct"),
                    func.coalesce(func.sum(direct_perf.c.wrong_count), 0).label("rollup_wrong"),
                    func.coalesce(func.sum(direct_perf.c.blank_count), 0).label("rollup_blank"),
                )
                .select_from(topic_closure)
                .outerjoin(
                    direct_perf,
                    direct_perf.c.topic_id == topic_closure.c.descendant_id,
                )
                .group_by(topic_closure.c.ancestor_id)
            )
        ).all()

        direct_stats: dict[UUID, TopicPerformanceCounts] = {}
        rollup_stats: dict[UUID, TopicPerformanceCounts] = {}
        for row in rollup_rows:
            tid: UUID = row.topic_id
            direct_stats[tid] = TopicPerformanceCounts(
                correct_count=int(row.direct_correct or 0),
                wrong_count=int(row.direct_wrong or 0),
                blank_count=int(row.direct_blank or 0),
            )
            rollup_stats[tid] = TopicPerformanceCounts(
                correct_count=int(row.rollup_correct or 0),
                wrong_count=int(row.rollup_wrong or 0),
                blank_count=int(row.rollup_blank or 0),
            )

        return ExamPerformanceSnapshot(
            completed_simulations_count=completed_simulations_count,
            overall_counts=overall_counts,
            direct_stats_by_topic=direct_stats,
            rollup_stats_by_topic=rollup_stats,
        )

    async def get_llm_usage_summary(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID | None = None,
        days: int = 30,
    ) -> LLMUsageSnapshot:
        """Aggregate owner-scoped UTC daily spend and windowed usage from ``llm_usage_logs``.

        Args:
            session (AsyncSession): Active async PostgreSQL session.
            owner_id (UUID): Authenticated or local owner identifier.
            exam_id (UUID | None, optional): Optional exam UUID filter applied to period totals
                and breakdowns. Defaults to ``None``.
            days (int, optional): Lookback window in days (``1..365``). Defaults to ``30``.

        Returns:
            LLMUsageSnapshot: UTC daily spend, windowed totals, cache counts, and breakdowns by
                exam, ``agent_role``, and ``model``.
        """
        day_start = utc_day_start()
        window_start = utc_now() - timedelta(days=days)

        daily_raw = await session.scalar(
            select(func.coalesce(func.sum(LLMUsageLog.estimated_cost_usd), ZERO_USD)).where(
                LLMUsageLog.owner_id == owner_id,
                LLMUsageLog.created_at >= day_start,
            )
        )
        daily_spent_usd = quantize_usd(daily_raw if daily_raw is not None else ZERO_USD)

        base_filters = [
            LLMUsageLog.owner_id == owner_id,
            LLMUsageLog.created_at >= window_start,
        ]
        if exam_id is not None:
            base_filters.append(LLMUsageLog.exam_id == exam_id)

        cached_sum = func.coalesce(
            func.sum(case((LLMUsageLog.cached.is_(True), 1), else_=0)).cast(Integer),
            0,
        )
        prompt_sum = func.coalesce(func.sum(LLMUsageLog.prompt_tokens), 0)
        completion_sum = func.coalesce(func.sum(LLMUsageLog.completion_tokens), 0)
        cost_sum = func.coalesce(func.sum(LLMUsageLog.estimated_cost_usd), ZERO_USD)

        totals_row = (
            await session.execute(
                select(
                    func.count(LLMUsageLog.id).label("call_count"),
                    cached_sum.label("cached_call_count"),
                    prompt_sum.label("prompt_tokens"),
                    completion_sum.label("completion_tokens"),
                    cost_sum.label("cost_usd"),
                ).where(*base_filters)
            )
        ).one()

        exam_rows = (
            await session.execute(
                select(
                    LLMUsageLog.exam_id.label("exam_id"),
                    Exam.name.label("exam_name"),
                    func.count(LLMUsageLog.id).label("call_count"),
                    cached_sum.label("cached_call_count"),
                    prompt_sum.label("prompt_tokens"),
                    completion_sum.label("completion_tokens"),
                    cost_sum.label("cost_usd"),
                )
                .select_from(LLMUsageLog)
                .outerjoin(
                    Exam,
                    and_(Exam.id == LLMUsageLog.exam_id, Exam.owner_id == owner_id),
                )
                .where(*base_filters)
                .group_by(LLMUsageLog.exam_id, Exam.name)
                .order_by(cost_sum.desc(), func.count(LLMUsageLog.id).desc())
            )
        ).all()

        by_exam = [
            RawUsageBucketRow(
                key=str(row.exam_id) if row.exam_id is not None else "unassigned",
                label=row.exam_name if row.exam_name is not None else "Sistema / Sem exame",
                call_count=int(row.call_count or 0),
                cached_call_count=int(row.cached_call_count or 0),
                prompt_tokens=int(row.prompt_tokens or 0),
                completion_tokens=int(row.completion_tokens or 0),
                estimated_cost_usd=quantize_usd(row.cost_usd),
            )
            for row in exam_rows
        ]

        role_rows = (
            await session.execute(
                select(
                    LLMUsageLog.agent_role.label("agent_role"),
                    func.count(LLMUsageLog.id).label("call_count"),
                    cached_sum.label("cached_call_count"),
                    prompt_sum.label("prompt_tokens"),
                    completion_sum.label("completion_tokens"),
                    cost_sum.label("cost_usd"),
                )
                .where(*base_filters)
                .group_by(LLMUsageLog.agent_role)
                .order_by(cost_sum.desc(), LLMUsageLog.agent_role.asc())
            )
        ).all()

        by_agent_role = [
            RawUsageBucketRow(
                key=str(row.agent_role),
                label=str(row.agent_role),
                call_count=int(row.call_count or 0),
                cached_call_count=int(row.cached_call_count or 0),
                prompt_tokens=int(row.prompt_tokens or 0),
                completion_tokens=int(row.completion_tokens or 0),
                estimated_cost_usd=quantize_usd(row.cost_usd),
            )
            for row in role_rows
        ]

        model_rows = (
            await session.execute(
                select(
                    LLMUsageLog.model.label("model"),
                    func.count(LLMUsageLog.id).label("call_count"),
                    cached_sum.label("cached_call_count"),
                    prompt_sum.label("prompt_tokens"),
                    completion_sum.label("completion_tokens"),
                    cost_sum.label("cost_usd"),
                )
                .where(*base_filters)
                .group_by(LLMUsageLog.model)
                .order_by(cost_sum.desc(), LLMUsageLog.model.asc())
            )
        ).all()

        by_model = [
            RawUsageBucketRow(
                key=str(row.model),
                label=str(row.model),
                call_count=int(row.call_count or 0),
                cached_call_count=int(row.cached_call_count or 0),
                prompt_tokens=int(row.prompt_tokens or 0),
                completion_tokens=int(row.completion_tokens or 0),
                estimated_cost_usd=quantize_usd(row.cost_usd),
            )
            for row in model_rows
        ]

        return LLMUsageSnapshot(
            daily_spent_usd=daily_spent_usd,
            period_call_count=int(totals_row.call_count or 0),
            period_cached_call_count=int(totals_row.cached_call_count or 0),
            total_prompt_tokens=int(totals_row.prompt_tokens or 0),
            total_completion_tokens=int(totals_row.completion_tokens or 0),
            total_cost_usd=quantize_usd(totals_row.cost_usd),
            by_exam=by_exam,
            by_agent_role=by_agent_role,
            by_model=by_model,
        )
