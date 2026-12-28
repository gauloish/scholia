"""PostgreSQL repository for async jobs, ``SKIP LOCKED`` claims, traces, and ``NOTIFY`` events.

Implements the persistence and notification contract specified in
``docs/specs/03-data-storage-and-async.md`` (Sections 3.8 and 5).
"""

from __future__ import annotations

import random
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.errors import InvalidStateTransitionError, ResourceNotFoundError
from scholia.db.base import JobStatus, JobType, utc_now
from scholia.db.models.operations import AgentExecutionTrace, Job
from scholia.modules.jobs.schemas import TERMINAL_JOB_STATUSES, JobEventPayload

JOB_EVENTS_CHANNEL = "scholia_job_events"
BASE_RETRY_BACKOFF_SECONDS = 10.0
MAX_RETRY_JITTER_SECONDS = 2.0

_CLAIM_NEXT_JOB_SQL = text(
    """
    UPDATE jobs
    SET status = 'processing',
        locked_by = :worker_id,
        locked_at = now(),
        heartbeat_at = now(),
        attempts = attempts + 1,
        updated_at = now()
    WHERE id = (
        SELECT id
        FROM jobs
        WHERE status = 'pending'
          AND cancel_requested = FALSE
          AND next_run_at <= now()
          AND (:allow_ingestion OR job_type NOT LIKE 'ingest_%')
        ORDER BY priority DESC, next_run_at ASC, created_at ASC
        FOR UPDATE SKIP LOCKED
        LIMIT 1
    )
    RETURNING id
    """
)

_TOUCH_HEARTBEAT_SQL = text(
    """
    UPDATE jobs
    SET heartbeat_at = now(),
        updated_at = now()
    WHERE id = :job_id
      AND status = 'processing'
      AND locked_by = :worker_id
    RETURNING id
    """
)

_NOTIFY_SQL = text("SELECT pg_notify(:channel, :payload)")


def compute_retry_backoff_seconds(
    attempts: int,
    *,
    jitter_seconds: float | None = None,
) -> float:
    """Compute exponential backoff delay ``(10s * 2^(attempts - 1)) + jitter``.

    Args:
        attempts (int): Number of attempts already executed for the job (``>= 1``).
        jitter_seconds (float | None, optional): Deterministic jitter override in seconds
            for tests. When ``None``, samples uniformly from ``[0.0, 2.0]``. Defaults to ``None``.

    Returns:
        float: Backoff delay in seconds before the next claim attempt.
    """
    exponent = max(attempts - 1, 0)
    jitter = (
        random.uniform(0.0, MAX_RETRY_JITTER_SECONDS)
        if jitter_seconds is None
        else max(jitter_seconds, 0.0)
    )
    return float(BASE_RETRY_BACKOFF_SECONDS * (2**exponent) + jitter)


class JobRepository:
    """SQLAlchemy repository encapsulating all owner-scoped and worker-side job queries."""

    async def emit_job_event(self, session: AsyncSession, job: Job) -> None:
        """Emit a compact ``pg_notify`` event on ``scholia_job_events`` within the active tx.

        Args:
            session (AsyncSession): Active transaction session where the job state was updated.
            job (Job): Persistent ``Job`` instance whose latest state will be broadcast.
        """
        payload = JobEventPayload.from_job(job).model_dump_json()
        await session.execute(
            _NOTIFY_SQL,
            {"channel": JOB_EVENTS_CHANNEL, "payload": payload},
        )

    async def create_job(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_type: JobType,
        exam_id: UUID | None = None,
        payload_json: dict[str, Any] | None = None,
        priority: int = 0,
        max_attempts: int = 3,
        stage_code: str | None = "queued",
        stage_message: str | None = None,
    ) -> Job:
        """Insert a new ``pending`` job row and emit its initial ``pg_notify`` event.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Tenant owner identifier.
            job_type (JobType): Canonical worker pipeline type.
            exam_id (UUID | None, optional): Optional associated exam identifier.
            payload_json (dict[str, Any] | None, optional): Structured input payload.
            priority (int, optional): Scheduling priority (higher runs first). Defaults to ``0``.
            max_attempts (int, optional): Maximum attempts before failure. Defaults to ``3``.
            stage_code (str | None, optional): Initial stage identifier. Defaults to ``"queued"``.
            stage_message (str | None, optional): Optional human-readable initial message.

        Returns:
            Job: Flushed ``Job`` ORM instance ready for transaction commit.
        """
        job = Job(
            owner_id=owner_id,
            exam_id=exam_id,
            job_type=job_type.value,
            status=JobStatus.PENDING.value,
            priority=priority,
            payload_json=payload_json or {},
            max_attempts=max_attempts,
            stage_code=stage_code,
            stage_message=stage_message,
        )
        session.add(job)
        await session.flush()
        await self.emit_job_event(session, job)
        return job

    async def get_by_id(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> Job | None:
        """Fetch a single job strictly scoped to ``owner_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            job_id (UUID): Target job UUID.

        Returns:
            Job | None: Matching ``Job`` row, or ``None`` if absent or owned by another user.
        """
        stmt = select(Job).where(Job.id == job_id, Job.owner_id == owner_id)
        return await session.scalar(stmt)

    async def list_jobs(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID | None = None,
        status: JobStatus | None = None,
        job_type: JobType | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Job], int]:
        """List owner-scoped jobs with optional filters and deterministic reverse-time ordering.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID | None, optional): Optional exam UUID filter.
            status (JobStatus | None, optional): Optional lifecycle status filter.
            job_type (JobType | None, optional): Optional pipeline type filter.
            page (int, optional): 1-based page index. Defaults to ``1``.
            page_size (int, optional): Maximum items per page. Defaults to ``20``.

        Returns:
            tuple[list[Job], int]: Slice of matching ``Job`` rows and total matching row count.
        """
        conditions: list[Any] = [Job.owner_id == owner_id]
        if exam_id is not None:
            conditions.append(Job.exam_id == exam_id)
        if status is not None:
            conditions.append(Job.status == status.value)
        if job_type is not None:
            conditions.append(Job.job_type == job_type.value)

        count_stmt = select(func.count(Job.id)).where(*conditions)
        total = int(await session.scalar(count_stmt) or 0)

        offset = (page - 1) * page_size
        items_stmt = (
            select(Job)
            .where(*conditions)
            .order_by(Job.created_at.desc(), Job.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        rows = list((await session.scalars(items_stmt)).all())
        return rows, total

    async def list_traces(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> list[AgentExecutionTrace]:
        """List ordered agent execution trace steps for an owner-scoped job.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            job_id (UUID): Parent job UUID.

        Returns:
            list[AgentExecutionTrace]: Trace records sorted by ``step_index`` and ``created_at``.
        """
        stmt = (
            select(AgentExecutionTrace)
            .where(
                AgentExecutionTrace.job_id == job_id,
                AgentExecutionTrace.owner_id == owner_id,
            )
            .order_by(AgentExecutionTrace.step_index.asc(), AgentExecutionTrace.created_at.asc())
        )
        return list((await session.scalars(stmt)).all())

    async def request_cancel(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> Job:
        """Cancel a ``pending`` job immediately or flag a ``processing`` job for cooperative stop.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            job_id (UUID): Target job UUID.

        Returns:
            Job: Updated ``Job`` ORM row after flushing and emitting ``pg_notify``.

        Raises:
            ResourceNotFoundError: If ``job_id`` does not exist or belongs to another owner.
            InvalidStateTransitionError: If the job is already in a terminal status.
        """
        stmt = select(Job).where(Job.id == job_id, Job.owner_id == owner_id).with_for_update()
        job = await session.scalar(stmt)
        if job is None:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")

        current_status = JobStatus(job.status)
        if current_status in TERMINAL_JOB_STATUSES:
            raise InvalidStateTransitionError(
                f"Cannot cancel job '{job_id}' because it is already in terminal status "
                f"'{current_status.value}'."
            )

        now = utc_now()
        job.cancel_requested = True
        job.updated_at = now

        if current_status == JobStatus.PENDING:
            job.status = JobStatus.CANCELLED.value
            job.completed_at = now
            job.stage_code = "cancelled"
            job.stage_message = "Job cancelado antes do início da execução."
        else:
            job.stage_message = "Cancelamento solicitado; aguardando parada segura."

        await session.flush()
        await self.emit_job_event(session, job)
        return job

    async def claim_next_job(
        self,
        session: AsyncSession,
        *,
        worker_id: str,
        allow_ingestion: bool,
    ) -> Job | None:
        """Atomically claim the highest-priority runnable job using ``FOR UPDATE SKIP LOCKED``.

        Args:
            session (AsyncSession): Active database session.
            worker_id (str): Unique identifier of the claiming worker instance.
            allow_ingestion (bool): Whether ``ingest_*`` jobs may be claimed on this poll.

        Returns:
            Job | None: Claimed ``Job`` instance now in ``processing`` status, or ``None``.
        """
        result = await session.execute(
            _CLAIM_NEXT_JOB_SQL,
            {"worker_id": worker_id, "allow_ingestion": allow_ingestion},
        )
        claimed_id: UUID | None = result.scalar_one_or_none()
        if claimed_id is None:
            return None

        job = await session.get(Job, claimed_id)
        if job is None:  # pragma: no cover - defensive guard inside same transaction
            return None

        await self.emit_job_event(session, job)
        return job

    async def touch_heartbeat(
        self,
        session: AsyncSession,
        *,
        job_id: UUID,
        worker_id: str,
    ) -> bool:
        """Refresh ``heartbeat_at`` for an actively processing job owned by ``worker_id``.

        Args:
            session (AsyncSession): Active database session.
            job_id (UUID): Running job UUID.
            worker_id (str): Worker lease identifier currently holding the job.

        Returns:
            bool: ``True`` if the lease is still held and was refreshed, ``False`` otherwise.
        """
        result = await session.execute(
            _TOUCH_HEARTBEAT_SQL,
            {"job_id": job_id, "worker_id": worker_id},
        )
        return result.scalar_one_or_none() is not None

    async def is_cancel_requested(self, session: AsyncSession, *, job_id: UUID) -> bool:
        """Check whether cooperative cancellation has been requested for ``job_id``.

        Args:
            session (AsyncSession): Active database session.
            job_id (UUID): Running job UUID.

        Returns:
            bool: ``True`` when ``cancel_requested`` is set, ``False`` otherwise.
        """
        stmt = select(Job.cancel_requested).where(Job.id == job_id)
        return bool(await session.scalar(stmt) or False)

    async def update_progress(
        self,
        session: AsyncSession,
        *,
        job_id: UUID,
        progress_current: int,
        progress_total: int,
        stage_code: str | None = None,
        stage_message: str | None = None,
    ) -> Job | None:
        """Persist incremental job progress and emit a ``pg_notify`` update event.

        Args:
            session (AsyncSession): Active database session.
            job_id (UUID): Target job UUID.
            progress_current (int): Completed work units (clamped to ``>= 0``).
            progress_total (int): Total expected work units (clamped to ``>= 0``).
            stage_code (str | None, optional): Updated machine-readable stage code.
            stage_message (str | None, optional): Updated human-readable progress message.

        Returns:
            Job | None: Updated ``Job`` row, or ``None`` if the row no longer exists.
        """
        job = await session.get(Job, job_id)
        if job is None:
            return None

        job.progress_current = max(progress_current, 0)
        job.progress_total = max(progress_total, 0)
        if stage_code is not None:
            job.stage_code = stage_code
        if stage_message is not None:
            job.stage_message = stage_message
        job.updated_at = utc_now()

        await session.flush()
        await self.emit_job_event(session, job)
        return job

    async def mark_ready(
        self,
        session: AsyncSession,
        *,
        job_id: UUID,
        result_json: dict[str, Any] | None = None,
        stage_code: str = "completed",
        stage_message: str | None = "Concluído com sucesso.",
    ) -> Job | None:
        """Transition a processing job into terminal ``ready`` status and emit ``pg_notify``.

        Args:
            session (AsyncSession): Active database session.
            job_id (UUID): Completed job UUID.
            result_json (dict[str, Any] | None, optional): Structured completion output payload.
            stage_code (str, optional): Terminal stage code. Defaults to ``"completed"``.
            stage_message (str | None, optional): Human-readable completion summary.

        Returns:
            Job | None: Updated ``Job`` row, or ``None`` if the row no longer exists.
        """
        job = await session.get(Job, job_id)
        if job is None:
            return None

        now = utc_now()
        job.status = JobStatus.READY.value
        job.result_json = result_json
        job.error_code = None
        job.error_message = None
        job.stage_code = stage_code
        job.stage_message = stage_message
        if job.progress_total > 0 and job.progress_current < job.progress_total:
            job.progress_current = job.progress_total
        job.locked_by = None
        job.locked_at = None
        job.completed_at = now
        job.updated_at = now

        await session.flush()
        await self.emit_job_event(session, job)
        return job

    async def mark_cancelled(
        self,
        session: AsyncSession,
        *,
        job_id: UUID,
        stage_message: str = "Execução cancelada cooperativamente pelo usuário.",
    ) -> Job | None:
        """Transition a processing job into terminal ``cancelled`` status and emit ``pg_notify``.

        Args:
            session (AsyncSession): Active database session.
            job_id (UUID): Cancelled job UUID.
            stage_message (str, optional): Human-readable cancellation summary.

        Returns:
            Job | None: Updated ``Job`` row, or ``None`` if the row no longer exists.
        """
        job = await session.get(Job, job_id)
        if job is None:
            return None

        now = utc_now()
        job.status = JobStatus.CANCELLED.value
        job.cancel_requested = True
        job.stage_code = "cancelled"
        job.stage_message = stage_message
        job.locked_by = None
        job.locked_at = None
        job.completed_at = now
        job.updated_at = now

        await session.flush()
        await self.emit_job_event(session, job)
        return job

    async def mark_failed_or_retry(
        self,
        session: AsyncSession,
        *,
        job_id: UUID,
        error_code: str,
        error_message: str,
        retryable: bool,
        backoff_seconds: float | None = None,
    ) -> Job | None:
        """Requeue a transient job failure with exponential backoff or mark it terminally failed.

        Args:
            session (AsyncSession): Active database session.
            job_id (UUID): Failed job UUID.
            error_code (str): Canonical snake_case error code.
            error_message (str): Detailed failure message for diagnostics.
            retryable (bool): Whether the error class permits automatic retry.
            backoff_seconds (float | None, optional): Explicit retry delay override in seconds.
                When ``None``, uses ``compute_retry_backoff_seconds(job.attempts)``.

        Returns:
            Job | None: Updated ``Job`` row, or ``None`` if the row no longer exists.
        """
        job = await session.get(Job, job_id)
        if job is None:
            return None

        now = utc_now()
        job.error_code = error_code
        job.error_message = error_message
        job.locked_by = None
        job.locked_at = None
        job.heartbeat_at = None
        job.updated_at = now

        if retryable and job.attempts < job.max_attempts:
            delay = (
                compute_retry_backoff_seconds(job.attempts)
                if backoff_seconds is None
                else max(backoff_seconds, 0.0)
            )
            job.status = JobStatus.PENDING.value
            job.next_run_at = now + timedelta(seconds=delay)
            job.stage_code = "retry_scheduled"
            job.stage_message = (
                f"Tentativa {job.attempts}/{job.max_attempts} falhou ({error_code}); "
                "nova tentativa agendada."
            )
        else:
            job.status = JobStatus.FAILED.value
            job.completed_at = now
            job.stage_code = "failed"
            job.stage_message = error_message[:300]

        await session.flush()
        await self.emit_job_event(session, job)
        return job

    async def recover_stale_jobs(
        self,
        session: AsyncSession,
        *,
        lock_timeout_seconds: int,
    ) -> list[Job]:
        """Requeue or fail ``processing`` jobs whose worker heartbeat exceeded the lock timeout.

        Args:
            session (AsyncSession): Active database session.
            lock_timeout_seconds (int): Maximum allowed age in seconds since the last heartbeat.

        Returns:
            list[Job]: Recovered jobs whose state was updated and broadcast via ``pg_notify``.
        """
        cutoff = utc_now() - timedelta(seconds=lock_timeout_seconds)
        stale_stmt = (
            select(Job)
            .where(
                Job.status == JobStatus.PROCESSING.value,
                func.coalesce(Job.heartbeat_at, Job.locked_at) < cutoff,
            )
            .with_for_update(skip_locked=True)
        )
        stale_jobs = list((await session.scalars(stale_stmt)).all())
        if not stale_jobs:
            return []

        now = utc_now()
        for job in stale_jobs:
            job.locked_by = None
            job.locked_at = None
            job.heartbeat_at = None
            job.updated_at = now

            if job.cancel_requested:
                job.status = JobStatus.CANCELLED.value
                job.completed_at = now
                job.stage_code = "cancelled"
                job.stage_message = "Job cancelado após expiração de heartbeat."
            elif job.attempts < job.max_attempts:
                job.status = JobStatus.PENDING.value
                job.next_run_at = now
                job.stage_code = "requeued"
                job.stage_message = "Reenfileirado automaticamente após expiração de heartbeat."
            else:
                job.status = JobStatus.FAILED.value
                job.completed_at = now
                job.error_code = "worker_timeout"
                job.error_message = (
                    f"Job exceeded lock timeout ({lock_timeout_seconds}s) after "
                    f"{job.attempts}/{job.max_attempts} attempts."
                )
                job.stage_code = "failed"
                job.stage_message = "Tempo limite do worker excedido."

            await session.flush()
            await self.emit_job_event(session, job)

        return stale_jobs
