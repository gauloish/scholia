"""Pydantic schemas for asynchronous job status, SSE event payloads, and agent execution traces."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from scholia.db.base import JobStatus, JobType, TraceStatus
from scholia.db.models.operations import Job

TERMINAL_JOB_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.READY,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
    }
)


class JobRead(BaseModel):
    """Full persistent state of an asynchronous background job.

    Attributes:
        id (UUID): Unique job identifier.
        exam_id (UUID | None): Optional parent exam scope associated with the job.
        job_type (JobType): Canonical worker pipeline type.
        status (JobStatus): Current lifecycle state of the job.
        priority (int): Scheduling priority (higher runs first).
        progress_current (int): Completed work units in the active stage.
        progress_total (int): Total expected work units in the active stage.
        stage_code (str | None): Machine-readable identifier of the current execution stage.
        stage_message (str | None): Human-readable description of current progress.
        payload_json (dict[str, Any]): Input parameters captured when the job was enqueued.
        result_json (dict[str, Any] | None): Structured output summary persisted upon completion.
        error_code (str | None): Canonical error code if the job failed or retried.
        error_message (str | None): Detailed error diagnostic message if an error occurred.
        attempts (int): Number of execution attempts claimed so far.
        max_attempts (int): Maximum allowed attempts before transitioning to ``failed``.
        next_run_at (datetime): Earliest UTC timestamp when the job is eligible to be claimed.
        locked_by (str | None): Active worker identifier holding the execution lease.
        locked_at (datetime | None): UTC timestamp when the current lease was acquired.
        heartbeat_at (datetime | None): Last UTC heartbeat timestamp emitted by the active worker.
        cancel_requested (bool): Whether cooperative cancellation has been requested.
        completed_at (datetime | None): UTC timestamp when the job reached a terminal state.
        created_at (datetime): UTC creation timestamp.
        updated_at (datetime): Last UTC modification timestamp.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    exam_id: UUID | None
    job_type: JobType
    status: JobStatus
    priority: int
    progress_current: int
    progress_total: int
    stage_code: str | None
    stage_message: str | None
    payload_json: dict[str, Any]
    result_json: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    attempts: int
    max_attempts: int
    next_run_at: datetime
    locked_by: str | None
    locked_at: datetime | None
    heartbeat_at: datetime | None
    cancel_requested: bool
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class JobEventPayload(BaseModel):
    """Compact JSON payload (< 1 KB) transmitted over PostgreSQL ``NOTIFY`` and SSE streams.

    Attributes:
        job_id (UUID): Target job identifier.
        owner_id (UUID): Owner identifier used to enforce tenant isolation on SSE delivery.
        exam_id (UUID | None): Optional exam identifier associated with the job.
        job_type (JobType): Canonical job type.
        status (JobStatus): Current job lifecycle status.
        progress_current (int): Completed work units in the active stage.
        progress_total (int): Total work units expected in the active stage.
        stage_code (str | None): Machine-readable current stage identifier.
        stage_message (str | None): Human-readable progress message.
        error_code (str | None): Canonical error code when an error occurred.
    """

    job_id: UUID
    owner_id: UUID
    exam_id: UUID | None
    job_type: JobType
    status: JobStatus
    progress_current: int
    progress_total: int
    stage_code: str | None
    stage_message: str | None
    error_code: str | None

    @classmethod
    def from_job(cls, job: Job) -> JobEventPayload:
        """Build a compact event payload from a persistent ``Job`` ORM row.

        Args:
            job (Job): SQLAlchemy ``Job`` instance with current state populated.

        Returns:
            JobEventPayload: Compact serializable event payload suitable for ``pg_notify`` and SSE.
        """
        return cls(
            job_id=job.id,
            owner_id=job.owner_id,
            exam_id=job.exam_id,
            job_type=JobType(job.job_type),
            status=JobStatus(job.status),
            progress_current=job.progress_current,
            progress_total=job.progress_total,
            stage_code=job.stage_code,
            stage_message=job.stage_message,
            error_code=job.error_code,
        )

    @property
    def is_terminal(self) -> bool:
        """Return whether the event represents a terminal job lifecycle state.

        Returns:
            bool: ``True`` if ``status`` is ``ready``, ``failed``, or ``cancelled``.
        """
        return self.status in TERMINAL_JOB_STATUSES


class AgentExecutionTraceRead(BaseModel):
    """Structured execution trace step returned by ``GET /api/v1/jobs/{job_id}/traces``.

    Attributes:
        id (UUID): Unique trace record identifier.
        exam_id (UUID | None): Optional associated exam identifier.
        job_id (UUID): Parent asynchronous job identifier.
        trace_id (UUID): Correlation UUID grouping steps of a single workflow execution.
        step_index (int): Zero-based ordinal sequence number within the job trace.
        agent_role (str): Role of the agent emitting this trace step.
        prompt_version (str): Versioned prompt template identifier (e.g., ``v1``).
        model (str): Resolved LLM provider/model identifier used in this step.
        retrieved_chunks_json (list[dict[str, Any]]): Retrieved RAG chunk references and scores.
        few_shot_question_ids (list[str]): Past question IDs injected as style few-shots.
        tool_calls_json (list[dict[str, Any]]): Tool invocations executed during the step.
        raw_prompt_messages (list[dict[str, Any]] | None): Optional raw prompt payload
            (subject to retention pruning).
        structured_output_json (dict[str, Any] | None): Validated structured output emitted.
        critic_verdict_json (dict[str, Any] | None): Critic verdict metadata if applicable.
        latency_ms (int): End-to-end step execution latency in milliseconds.
        status (TraceStatus): Step outcome (``success``, ``rejected``, or ``error``).
        error_message (str | None): Optional diagnostic message on step failure.
        created_at (datetime): UTC creation timestamp of the trace step.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    exam_id: UUID | None
    job_id: UUID
    trace_id: UUID
    step_index: int
    agent_role: str
    prompt_version: str
    model: str
    retrieved_chunks_json: list[dict[str, Any]]
    few_shot_question_ids: list[str]
    tool_calls_json: list[dict[str, Any]]
    raw_prompt_messages: list[dict[str, Any]] | None
    structured_output_json: dict[str, Any] | None
    critic_verdict_json: dict[str, Any] | None
    latency_ms: int
    status: TraceStatus
    error_message: str | None
    created_at: datetime
