"""Persistence and retention pruning for ``agent_execution_traces``.

Implements Section 5.2 of ``docs/specs/06-agentic-architecture-and-llm-ops.md`` (``RF-15``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.db.base import TraceStatus, utc_now
from scholia.db.models.operations import AgentExecutionTrace


@dataclass(frozen=True, slots=True)
class AgentTraceRecord:
    """Structured input record persisted as one step in ``agent_execution_traces``.

    Attributes:
        owner_id (UUID): Tenant owner identifier.
        exam_id (UUID | None): Optional parent exam UUID.
        job_id (UUID): Parent async job UUID.
        trace_id (UUID): Correlation UUID grouping steps of one logical workflow run.
        step_index (int): Zero-based sequential step number inside the job trace.
        agent_role (str): Logical agent role name (e.g., ``question_generator``).
        prompt_version (str): Versioned prompt identifier (e.g., ``v1``).
        model (str): Resolved provider/model identifier used in this step.
        latency_ms (int): Step execution latency in milliseconds.
        status (TraceStatus): Step outcome (``success``, ``rejected``, or ``error``).
        retrieved_chunks_json (list[dict[str, Any]]): Retrieved RAG chunk summaries and scores.
        few_shot_question_ids (list[str]): Past-question IDs injected as style references.
        tool_calls_json (list[dict[str, Any]]): Tool invocations executed during the step.
        raw_prompt_messages (list[dict[str, Any]] | None): Optional full prompt messages
            (persisted only when ``TRACE_STORE_FULL_PROMPTS=true``).
        structured_output_json (dict[str, Any] | None): Validated structured output emitted.
        critic_verdict_json (dict[str, Any] | None): Critic verdict metadata if applicable.
        error_message (str | None): Optional diagnostic error text on failure.
    """

    owner_id: UUID
    exam_id: UUID | None
    job_id: UUID
    trace_id: UUID
    step_index: int
    agent_role: str
    prompt_version: str
    model: str
    latency_ms: int
    status: TraceStatus
    retrieved_chunks_json: list[dict[str, Any]] = field(default_factory=list)
    few_shot_question_ids: list[str] = field(default_factory=list)
    tool_calls_json: list[dict[str, Any]] = field(default_factory=list)
    raw_prompt_messages: list[dict[str, Any]] | None = None
    structured_output_json: dict[str, Any] | None = None
    critic_verdict_json: dict[str, Any] | None = None
    error_message: str | None = None


class AgentTraceRepository:
    """SQLAlchemy repository for recording agent execution traces and pruning expired prompts."""

    async def record_trace(
        self,
        session: AsyncSession,
        *,
        record: AgentTraceRecord,
        store_full_prompts: bool = True,
    ) -> AgentExecutionTrace:
        """Persist a structured execution trace step into ``agent_execution_traces``.

        Args:
            session (AsyncSession): Active async database session.
            record (AgentTraceRecord): Structured trace step payload.
            store_full_prompts (bool, optional): Mirrors ``TRACE_STORE_FULL_PROMPTS``. When
                ``False``, ``raw_prompt_messages`` is omitted (stored as ``NULL``).
                Defaults to ``True``.

        Returns:
            AgentExecutionTrace: Newly flushed ORM trace row.
        """
        row = AgentExecutionTrace(
            owner_id=record.owner_id,
            exam_id=record.exam_id,
            job_id=record.job_id,
            trace_id=record.trace_id,
            step_index=record.step_index,
            agent_role=record.agent_role,
            prompt_version=record.prompt_version,
            model=record.model,
            retrieved_chunks_json=record.retrieved_chunks_json,
            few_shot_question_ids=record.few_shot_question_ids,
            tool_calls_json=record.tool_calls_json,
            raw_prompt_messages=record.raw_prompt_messages if store_full_prompts else None,
            structured_output_json=record.structured_output_json,
            critic_verdict_json=record.critic_verdict_json,
            latency_ms=max(record.latency_ms, 0),
            status=record.status.value,
            error_message=record.error_message,
        )
        session.add(row)
        await session.flush()
        return row

    async def prune_expired_raw_prompts(
        self,
        session: AsyncSession,
        *,
        retention_days: int,
    ) -> int:
        """Nullify ``raw_prompt_messages`` older than ``retention_days`` while preserving metadata.

        Args:
            session (AsyncSession): Active async database session.
            retention_days (int): Retention window in days (``TRACE_RETENTION_DAYS``).

        Returns:
            int: Number of trace rows whose ``raw_prompt_messages`` column was cleared.
        """
        cutoff = utc_now() - timedelta(days=retention_days)
        stmt = (
            update(AgentExecutionTrace)
            .where(
                AgentExecutionTrace.raw_prompt_messages.is_not(None),
                AgentExecutionTrace.created_at < cutoff,
            )
            .values(raw_prompt_messages=None)
        )
        result = await session.execute(stmt)
        await session.flush()
        return int(getattr(result, "rowcount", 0) or 0)
