"""Pure deterministic rollup and percentage calculations for syllabus and LLM analytics.

Side-effect-free helpers allow exhaustive unit verification of hierarchical topic rollups,
critical-gap flagging, and monetary/cache percentages independently from database sessions.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from scholia.ai.llm.budget import ZERO_USD, quantize_usd
from scholia.db.models.exam import SyllabusTopic
from scholia.modules.analytics.schemas import (
    CRITICAL_GAP_THRESHOLD_PERCENTAGE,
    LLMUsageBucket,
    TopicPerformanceNode,
)

PERCENT_QUANT = Decimal("0.01")
ZERO_PERCENT = Decimal("0.00")
HUNDRED = Decimal("100")


@dataclass(frozen=True, slots=True)
class TopicPerformanceCounts:
    """Raw answer counts aggregated for a topic or subtree across completed simulations.

    Attributes:
        correct_count (int): Total correct answers.
        wrong_count (int): Total wrong answers.
        blank_count (int): Total unanswered (blank) questions.
    """

    correct_count: int = 0
    wrong_count: int = 0
    blank_count: int = 0

    @property
    def total_questions(self) -> int:
        """Return total evaluated questions (``correct + wrong + blank``)."""
        return self.correct_count + self.wrong_count + self.blank_count

    @property
    def answered_count(self) -> int:
        """Return non-blank answers (``correct + wrong``)."""
        return self.correct_count + self.wrong_count


@dataclass(frozen=True, slots=True)
class RawUsageBucketRow:
    """Intermediate aggregated row returned by ``AnalyticsRepository`` for a usage bucket.

    Attributes:
        key (str): Grouping key (exam UUID, ``"unassigned"``, ``agent_role``, or ``model``).
        label (str | None): Optional human-readable label (e.g., exam name).
        call_count (int): Total calls in this bucket.
        cached_call_count (int): Calls served from response cache.
        prompt_tokens (int): Total input tokens.
        completion_tokens (int): Total output tokens.
        estimated_cost_usd (Decimal): Cumulative estimated USD spend.
    """

    key: str
    label: str | None
    call_count: int
    cached_call_count: int
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Decimal


def quantize_percentage(value: Decimal) -> Decimal:
    """Round a percentage ``Decimal`` to two decimal places using ``ROUND_HALF_UP``.

    Args:
        value (Decimal): Unrounded percentage value.

    Returns:
        Decimal: Rounded percentage with two decimal places.
    """
    return value.quantize(PERCENT_QUANT, rounding=ROUND_HALF_UP)


def compute_accuracy_percentage(correct: int, total: int) -> Decimal | None:
    """Compute accuracy percentage ``(correct / total) * 100``, or ``None`` when ``total <= 0``.

    Args:
        correct (int): Number of correct answers.
        total (int): Total evaluated questions (correct + wrong + blank).

    Returns:
        Decimal | None: Percentage rounded to 2 decimals, or ``None`` if ``total <= 0``.
    """
    if total <= 0:
        return None
    return quantize_percentage((Decimal(correct) / Decimal(total)) * HUNDRED)


def compute_rate_percentage(numerator: int, denominator: int) -> Decimal:
    """Compute a non-null rate percentage ``(numerator / denominator) * 100`` (``0.00`` if empty).

    Args:
        numerator (int): Count of positive events (e.g., cached calls).
        denominator (int): Total count of events (e.g., total calls).

    Returns:
        Decimal: Percentage rounded to 2 decimal places, defaulting to ``Decimal("0.00")``.
    """
    if denominator <= 0:
        return ZERO_PERCENT
    return quantize_percentage((Decimal(numerator) / Decimal(denominator)) * HUNDRED)


def compute_budget_utilization_percentage(spent_usd: Decimal, cap_usd: Decimal) -> Decimal:
    """Compute daily budget utilization percentage against ``cap_usd``.

    Args:
        spent_usd (Decimal): Current UTC daily spend in USD.
        cap_usd (Decimal): Configured daily spend cap in USD.

    Returns:
        Decimal: Utilization percentage rounded to 2 decimal places (``0.00`` if ``cap_usd <= 0``).
    """
    if cap_usd <= ZERO_USD:
        return ZERO_PERCENT
    return quantize_percentage((spent_usd / cap_usd) * HUNDRED)


def build_usage_bucket(row: RawUsageBucketRow) -> LLMUsageBucket:
    """Convert a ``RawUsageBucketRow`` into an API-ready ``LLMUsageBucket``.

    Args:
        row (RawUsageBucketRow): Aggregated counts and cost for one grouping bucket.

    Returns:
        LLMUsageBucket: Normalized bucket with cache hit rate, total tokens, and 6-decimal USD.
    """
    return LLMUsageBucket(
        key=row.key,
        label=row.label,
        call_count=row.call_count,
        cached_call_count=row.cached_call_count,
        cache_hit_rate_percentage=compute_rate_percentage(row.cached_call_count, row.call_count),
        prompt_tokens=row.prompt_tokens,
        completion_tokens=row.completion_tokens,
        total_tokens=row.prompt_tokens + row.completion_tokens,
        estimated_cost_usd=quantize_usd(row.estimated_cost_usd),
    )


def build_topic_performance_tree(
    topics: Sequence[SyllabusTopic],
    *,
    direct_chunk_ids_by_topic: Mapping[UUID, set[UUID]],
    direct_past_question_ids_by_topic: Mapping[UUID, set[UUID]],
    direct_stats_by_topic: Mapping[UUID, TopicPerformanceCounts],
    rollup_stats_by_topic: Mapping[UUID, TopicPerformanceCounts] | None = None,
    critical_threshold: Decimal = CRITICAL_GAP_THRESHOLD_PERCENTAGE,
) -> tuple[list[TopicPerformanceNode], list[UUID]]:
    """Build an ordered syllabus analytics tree with direct metrics, rollups, and gap detection.

    Deduplicates bibliographic chunk and past-question UUIDs across subtrees so shared chunks
    linked to sibling topics are counted once on their parent. Performance counts are rolled up
    across descendants (either using pre-computed SQL recursive CTE counts passed in
    ``rollup_stats_by_topic`` or summing recursively in-memory when omitted).

    Args:
        topics (Sequence[SyllabusTopic]): Flat list of all ``SyllabusTopic`` rows for an exam.
        direct_chunk_ids_by_topic (Mapping[UUID, set[UUID]]): Active chunk UUIDs linked directly
            to each topic.
        direct_past_question_ids_by_topic (Mapping[UUID, set[UUID]]): Active past-question UUIDs
            linked directly to each topic.
        direct_stats_by_topic (Mapping[UUID, TopicPerformanceCounts]): Direct completed-simulation
            answer counts per topic UUID.
        rollup_stats_by_topic (Mapping[UUID, TopicPerformanceCounts] | None, optional): Optional
            pre-computed subtree performance rollup from PostgreSQL ``WITH RECURSIVE``. When
            ``None``, subtrees are summed recursively in Python. Defaults to ``None``.
        critical_threshold (Decimal, optional): Accuracy threshold below which an attempted topic
            is flagged as a critical gap. Defaults to ``Decimal("60.00")``.

    Returns:
        tuple[list[TopicPerformanceNode], list[UUID]]: Pair ``(root_nodes, critical_topic_ids)``
            where ``critical_topic_ids`` lists all nodes in pre-order traversal whose rolled-up
            accuracy is strictly below ``critical_threshold``.
    """
    if not topics:
        return [], []

    topic_by_id: dict[UUID, SyllabusTopic] = {topic.id: topic for topic in topics}
    children_by_parent: dict[UUID | None, list[SyllabusTopic]] = defaultdict(list)

    for topic in topics:
        parent_key = topic.parent_id if topic.parent_id in topic_by_id else None
        children_by_parent[parent_key].append(topic)

    for siblings in children_by_parent.values():
        siblings.sort(key=lambda item: (item.order_index, item.created_at, str(item.id)))

    critical_topic_ids: list[UUID] = []

    def _build_node(
        topic: SyllabusTopic,
    ) -> tuple[TopicPerformanceNode, set[UUID], set[UUID], TopicPerformanceCounts]:
        direct_chunks = set(direct_chunk_ids_by_topic.get(topic.id, set()))
        subtree_chunks = set(direct_chunks)
        subtree_pqs = set(direct_past_question_ids_by_topic.get(topic.id, set()))
        direct_counts = direct_stats_by_topic.get(topic.id, TopicPerformanceCounts())

        acc_correct = direct_counts.correct_count
        acc_wrong = direct_counts.wrong_count
        acc_blank = direct_counts.blank_count

        child_nodes: list[TopicPerformanceNode] = []
        for child in children_by_parent.get(topic.id, ()):
            child_node, child_chunks, child_pqs, child_counts = _build_node(child)
            child_nodes.append(child_node)
            subtree_chunks.update(child_chunks)
            subtree_pqs.update(child_pqs)
            acc_correct += child_counts.correct_count
            acc_wrong += child_counts.wrong_count
            acc_blank += child_counts.blank_count

        computed_rollup = TopicPerformanceCounts(
            correct_count=acc_correct,
            wrong_count=acc_wrong,
            blank_count=acc_blank,
        )
        effective_rollup = (
            rollup_stats_by_topic.get(topic.id, TopicPerformanceCounts())
            if rollup_stats_by_topic is not None
            else computed_rollup
        )

        direct_acc = compute_accuracy_percentage(
            direct_counts.correct_count,
            direct_counts.total_questions,
        )
        rollup_acc = compute_accuracy_percentage(
            effective_rollup.correct_count,
            effective_rollup.total_questions,
        )
        is_critical = rollup_acc is not None and rollup_acc < critical_threshold

        node = TopicPerformanceNode(
            id=topic.id,
            parent_id=topic.parent_id,
            code=topic.code,
            title=topic.title,
            description=topic.description,
            order_index=topic.order_index,
            depth=topic.depth,
            direct_chunk_count=len(direct_chunks),
            total_chunk_count=len(subtree_chunks),
            past_question_count=len(subtree_pqs),
            direct_total_questions=direct_counts.total_questions,
            direct_answered_count=direct_counts.answered_count,
            direct_correct_count=direct_counts.correct_count,
            direct_wrong_count=direct_counts.wrong_count,
            direct_blank_count=direct_counts.blank_count,
            direct_accuracy_percentage=direct_acc,
            total_questions=effective_rollup.total_questions,
            answered_count=effective_rollup.answered_count,
            correct_count=effective_rollup.correct_count,
            wrong_count=effective_rollup.wrong_count,
            blank_count=effective_rollup.blank_count,
            accuracy_percentage=rollup_acc,
            is_critical_gap=is_critical,
            children=child_nodes,
        )
        return node, subtree_chunks, subtree_pqs, effective_rollup

    roots: list[TopicPerformanceNode] = []
    for root_topic in children_by_parent.get(None, ()):
        root_node, _, _, _ = _build_node(root_topic)
        roots.append(root_node)

    def _collect_critical(nodes: Sequence[TopicPerformanceNode]) -> None:
        for node in nodes:
            if node.is_critical_gap:
                critical_topic_ids.append(node.id)
            _collect_critical(node.children)

    _collect_critical(roots)
    return roots, critical_topic_ids
