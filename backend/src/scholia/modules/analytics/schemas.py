"""Pydantic v2 schemas for topic performance rollups (``RF-13``) and LLM usage (``RF-14``).

Implements Section 2.7 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

CRITICAL_GAP_THRESHOLD_PERCENTAGE = Decimal("60.00")


class TopicPerformanceNode(BaseModel):
    """Recursive syllabus topic node enriched with bibliography coverage and performance rollup.

    Direct metrics count completed simulation questions explicitly tagged to this topic.
    Rollup metrics aggregate this topic together with all descendant topics in its subtree.
    Accuracy percentages are ``None`` when zero questions have been evaluated for that scope.

    Attributes:
        id (UUID): Syllabus topic UUID.
        parent_id (UUID | None): Parent topic UUID, or ``None`` for root nodes.
        code (str | None): Optional syllabus code (e.g., ``"1.1"``).
        title (str): Human-readable topic title.
        description (str | None): Optional syllabus topic description.
        order_index (int): Zero-based sibling sort index.
        depth (int): Hierarchy depth (``0`` for roots).
        direct_chunk_count (int): Distinct active bibliography chunks linked directly to this node.
        total_chunk_count (int): Distinct active bibliography chunks across this node's subtree.
        past_question_count (int): Distinct active past-exam questions across this node's subtree.
        direct_total_questions (int): Completed simulation questions directly on this topic.
        direct_answered_count (int): Non-blank direct answers (correct + wrong).
        direct_correct_count (int): Direct correct answers.
        direct_wrong_count (int): Direct wrong answers.
        direct_blank_count (int): Direct blank answers.
        direct_accuracy_percentage (Decimal | None): Direct accuracy percentage (``0.00..100.00``)
            or ``None`` when ``direct_total_questions == 0``.
        total_questions (int): Subtree rollup of completed simulation questions.
        answered_count (int): Subtree rollup of non-blank answers (correct + wrong).
        correct_count (int): Subtree rollup of correct answers.
        wrong_count (int): Subtree rollup of wrong answers.
        blank_count (int): Subtree rollup of blank answers.
        accuracy_percentage (Decimal | None): Subtree rollup accuracy percentage
            (``0.00..100.00``) or ``None`` when ``total_questions == 0``.
        is_critical_gap (bool): ``True`` when ``total_questions > 0`` and
            ``accuracy_percentage < 60.00``.
        children (list[TopicPerformanceNode]): Ordered child topic analytics nodes.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_id: UUID | None
    code: str | None
    title: str
    description: str | None
    order_index: int
    depth: int
    direct_chunk_count: int
    total_chunk_count: int
    past_question_count: int
    direct_total_questions: int
    direct_answered_count: int
    direct_correct_count: int
    direct_wrong_count: int
    direct_blank_count: int
    direct_accuracy_percentage: Decimal | None
    total_questions: int
    answered_count: int
    correct_count: int
    wrong_count: int
    blank_count: int
    accuracy_percentage: Decimal | None
    is_critical_gap: bool
    children: list[TopicPerformanceNode] = Field(default_factory=list)


class ExamTopicAnalyticsResponse(BaseModel):
    """Exam-wide simulation summary paired with the hierarchical syllabus performance tree.

    Attributes:
        exam_id (UUID): Owning exam UUID.
        completed_simulations_count (int): Number of completed simulations included in metrics.
        total_questions_evaluated (int): Total questions across all completed simulations
            (including any questions whose original syllabus topic was deleted).
        overall_answered_count (int): Non-blank answers across all completed simulations.
        overall_correct_count (int): Correct answers across all completed simulations.
        overall_wrong_count (int): Wrong answers across all completed simulations.
        overall_blank_count (int): Blank answers across all completed simulations.
        overall_accuracy_percentage (Decimal | None): Overall accuracy percentage
            (``0.00..100.00``) or ``None`` when no completed questions exist.
        critical_threshold_percentage (Decimal): Threshold below which a topic is flagged as a
            critical gap (default ``60.00``).
        critical_topic_ids (list[UUID]): Ordered list of syllabus topic UUIDs flagged as critical
            gaps (``total_questions > 0`` and ``accuracy_percentage < 60.00``) for targeted
            remediation simulation workflows.
        topics (list[TopicPerformanceNode]): Nested syllabus tree with direct and rolled-up stats.
    """

    exam_id: UUID
    completed_simulations_count: int
    total_questions_evaluated: int
    overall_answered_count: int
    overall_correct_count: int
    overall_wrong_count: int
    overall_blank_count: int
    overall_accuracy_percentage: Decimal | None
    critical_threshold_percentage: Decimal = CRITICAL_GAP_THRESHOLD_PERCENTAGE
    critical_topic_ids: list[UUID] = Field(default_factory=list)
    topics: list[TopicPerformanceNode] = Field(default_factory=list)


class LLMUsageBucket(BaseModel):
    """Aggregated token, cache, and USD cost metrics for a single grouping dimension.

    Attributes:
        key (str): Dimension key (exam UUID string, ``agent_role``, or ``model`` identifier).
        label (str | None): Human-readable label (e.g., exam name for ``by_exam`` buckets).
        call_count (int): Total LLM/embedding calls in this bucket during the window.
        cached_call_count (int): Calls served from ``llm_response_cache`` (``cached = True``).
        cache_hit_rate_percentage (Decimal): Cache hit percentage (``0.00..100.00``).
        prompt_tokens (int): Cumulative input/prompt tokens.
        completion_tokens (int): Cumulative output/completion tokens.
        total_tokens (int): Sum of ``prompt_tokens + completion_tokens``.
        estimated_cost_usd (Decimal): Cumulative estimated USD spend (6 decimal places).
    """

    key: str
    label: str | None = None
    call_count: int
    cached_call_count: int
    cache_hit_rate_percentage: Decimal
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated_cost_usd: Decimal


class LLMUsageAnalyticsResponse(BaseModel):
    """Owner-scoped LLM spend, token consumption, cache efficiency, and daily UTC budget status.

    Attributes:
        window_days (int): Lookback window in days applied to period totals and breakdowns.
        exam_id (UUID | None): Optional exam filter applied to period totals and breakdowns.
        daily_spent_usd (Decimal): Owner's cumulative UTC daily spend today (6 decimal places).
        daily_cap_usd (Decimal): Configured hard cap ``MAX_DAILY_COST_USD`` (6 decimal places).
        daily_remaining_usd (Decimal): Remaining daily UTC allowance ``max(0, cap - spent)``.
        daily_utilization_percentage (Decimal): Percentage of ``daily_cap_usd`` consumed today
            (2 decimal places).
        period_call_count (int): Total calls recorded within the requested window/filter.
        period_cached_call_count (int): Cached calls within the requested window/filter.
        cache_hit_rate_percentage (Decimal): Cache hit percentage across the requested window.
        total_prompt_tokens (int): Cumulative input tokens within the requested window.
        total_completion_tokens (int): Cumulative output tokens within the requested window.
        total_tokens (int): Cumulative total tokens within the requested window.
        total_cost_usd (Decimal): Cumulative estimated USD spend within the requested window.
        by_exam (list[LLMUsageBucket]): Spend breakdown grouped by exam (including unassigned
            system calls under key ``"unassigned"`` when present).
        by_agent_role (list[LLMUsageBucket]): Spend breakdown grouped by ``agent_role``.
        by_model (list[LLMUsageBucket]): Spend breakdown grouped by provider ``model``.
    """

    window_days: int
    exam_id: UUID | None
    daily_spent_usd: Decimal
    daily_cap_usd: Decimal
    daily_remaining_usd: Decimal
    daily_utilization_percentage: Decimal
    period_call_count: int
    period_cached_call_count: int
    cache_hit_rate_percentage: Decimal
    total_prompt_tokens: int
    total_completion_tokens: int
    total_tokens: int
    total_cost_usd: Decimal
    by_exam: list[LLMUsageBucket] = Field(default_factory=list)
    by_agent_role: list[LLMUsageBucket] = Field(default_factory=list)
    by_model: list[LLMUsageBucket] = Field(default_factory=list)
