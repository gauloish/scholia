"""Asynchronous PostgreSQL ``SKIP LOCKED`` worker engine with semaphores, heartbeats, and recovery.

Implements the background execution loop specified in
``docs/specs/03-data-storage-and-async.md`` (Section 5.2).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.ai.llm.traces import AgentTraceRepository
from scholia.core.config import Settings
from scholia.core.errors import ScholiaError
from scholia.core.logging import bind_log_context, clear_log_context
from scholia.db.base import JobType
from scholia.db.models.operations import Job
from scholia.modules.jobs.errors import (
    JobCancelledError,
    JobExecutionError,
    is_retryable_error_code,
)
from scholia.modules.jobs.repository import JobRepository

INGESTION_JOB_TYPES: frozenset[str] = frozenset(
    {
        JobType.INGEST_SYLLABUS.value,
        JobType.INGEST_BIBLIOGRAPHY.value,
        JobType.INGEST_PAST_EXAM.value,
    }
)


def is_ingestion_job_type(job_type: str | JobType) -> bool:
    """Return whether ``job_type`` belongs to the memory-bounded ``ingest_*`` pipeline class.

    Args:
        job_type (str | JobType): Job type enum or raw database string.

    Returns:
        bool: ``True`` when the job type starts with ``ingest_``, ``False`` otherwise.
    """
    raw = job_type.value if isinstance(job_type, JobType) else job_type
    return raw in INGESTION_JOB_TYPES or raw.startswith("ingest_")


@dataclass(slots=True)
class JobContext:
    """Execution context injected into every registered worker job handler.

    Attributes:
        job (Job): Snapshot of the claimed ``Job`` row at execution start.
        settings (Settings): Active runtime application configuration.
        session_factory (async_sessionmaker[AsyncSession]): Factory for isolated DB transactions.
        repository (JobRepository): Repository used for progress reporting and cancellation checks.
        worker_id (str): Identifier of the worker process owning the job lease.
    """

    job: Job
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    repository: JobRepository
    worker_id: str

    async def report_progress(
        self,
        *,
        current: int,
        total: int,
        stage_code: str | None = None,
        stage_message: str | None = None,
    ) -> None:
        """Persist incremental progress and broadcast it over ``LISTEN/NOTIFY``.

        Args:
            current (int): Completed work units in the active stage.
            total (int): Total expected work units in the active stage.
            stage_code (str | None, optional): Machine-readable stage identifier.
            stage_message (str | None, optional): Human-readable progress message.
        """
        async with self.session_factory() as session:
            await self.repository.update_progress(
                session,
                job_id=self.job.id,
                progress_current=current,
                progress_total=total,
                stage_code=stage_code,
                stage_message=stage_message,
            )
            await session.commit()

    async def is_cancel_requested(self) -> bool:
        """Query PostgreSQL to check whether cooperative cancellation was requested.

        Returns:
            bool: ``True`` if ``jobs.cancel_requested`` is set, ``False`` otherwise.
        """
        async with self.session_factory() as session:
            return await self.repository.is_cancel_requested(session, job_id=self.job.id)

    async def check_cancelled(self) -> None:
        """Raise ``JobCancelledError`` if cooperative cancellation was requested for this job.

        Raises:
            JobCancelledError: When ``jobs.cancel_requested`` is ``True``.
        """
        if await self.is_cancel_requested():
            raise JobCancelledError(f"Cancellation requested for job '{self.job.id}'.")


JobHandler = Callable[[JobContext], Awaitable[dict[str, Any] | None]]


class JobWorker:
    """Concurrent PostgreSQL ``SKIP LOCKED`` job runner with RAM-protecting semaphores.

    Coordinates global concurrency (``WORKER_MAX_CONCURRENT_JOBS``), dedicated ingestion
    concurrency (``WORKER_MAX_CONCURRENT_INGESTION_JOBS``), periodic lease heartbeats,
    stale-lock recovery, exponential backoff retries, and cooperative cancellation.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        handlers: Mapping[JobType, JobHandler] | None = None,
        repository: JobRepository | None = None,
        worker_id: str | None = None,
        heartbeat_interval_seconds: float | None = None,
        lock_timeout_seconds: int | None = None,
        stale_sweep_interval_seconds: float | None = None,
        retry_backoff_override_seconds: float | None = None,
        trace_repository: AgentTraceRepository | None = None,
        trace_prune_interval_seconds: float | None = 86400.0,
    ) -> None:
        """Initialize the background job worker engine.

        Args:
            settings (Settings): Validated runtime configuration.
            session_factory (async_sessionmaker[AsyncSession]): Async SQLAlchemy session factory.
            handlers (Mapping[JobType, JobHandler] | None, optional): Registered coroutine
                handlers keyed by ``JobType``. Defaults to empty mapping.
            repository (JobRepository | None, optional): Repository override for tests.
                Defaults to a fresh ``JobRepository``.
            worker_id (str | None, optional): Explicit worker lease identifier.
                Defaults to ``"<hostname>-<pid>-<short_uuid>"``.
            heartbeat_interval_seconds (float | None, optional): Heartbeat cadence override
                in seconds (useful in tests). Defaults to
                ``settings.worker_heartbeat_interval_seconds``.
            lock_timeout_seconds (int | None, optional): Stale-lock timeout override in seconds.
                Defaults to ``settings.worker_lock_timeout_seconds``.
            stale_sweep_interval_seconds (float | None, optional): Periodic stale recovery interval.
                Defaults to ``min(heartbeat_interval, max(lock_timeout / 2, 1.0))``.
            retry_backoff_override_seconds (float | None, optional): Deterministic retry delay
                override in seconds (for fast integration tests). Defaults to ``None``.
            trace_repository (AgentTraceRepository | None, optional): Optional trace repository
                enabling periodic pruning of expired ``raw_prompt_messages``. Defaults to ``None``.
            trace_prune_interval_seconds (float | None, optional): Interval in seconds between
                periodic trace retention sweeps (defaults to ``86400.0``, i.e. 24 hours).
        """
        self._settings = settings
        self._session_factory = session_factory
        self._handlers: dict[JobType, JobHandler] = dict(handlers or {})
        self._repository = repository if repository is not None else JobRepository()
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid4().hex[:8]}"
        self._heartbeat_interval = (
            float(settings.worker_heartbeat_interval_seconds)
            if heartbeat_interval_seconds is None
            else heartbeat_interval_seconds
        )
        self._lock_timeout = (
            settings.worker_lock_timeout_seconds
            if lock_timeout_seconds is None
            else lock_timeout_seconds
        )
        self._stale_sweep_interval = (
            min(self._heartbeat_interval, max(self._lock_timeout / 2.0, 1.0))
            if stale_sweep_interval_seconds is None
            else stale_sweep_interval_seconds
        )
        self._retry_backoff_override = retry_backoff_override_seconds
        self._trace_repository = trace_repository
        self._trace_prune_interval = trace_prune_interval_seconds

        self._global_semaphore = asyncio.Semaphore(settings.worker_max_concurrent_jobs)
        self._ingestion_semaphore = asyncio.Semaphore(settings.worker_max_concurrent_ingestion_jobs)
        self._active_tasks: set[asyncio.Task[None]] = set()

    def register_handler(self, job_type: JobType, handler: JobHandler) -> None:
        """Register or replace the async execution handler for ``job_type``.

        Args:
            job_type (JobType): Canonical job type handled by ``handler``.
            handler (JobHandler): Async callable accepting ``JobContext`` and returning an
                optional JSON-serializable result summary dictionary.
        """
        self._handlers[job_type] = handler

    async def recover_stale_once(self) -> list[Job]:
        """Run a single stale-lock recovery pass against PostgreSQL.

        Returns:
            list[Job]: List of stale jobs requeued, cancelled, or marked ``worker_timeout``.
        """
        async with self._session_factory() as session:
            recovered = await self._repository.recover_stale_jobs(
                session,
                lock_timeout_seconds=self._lock_timeout,
            )
            await session.commit()
        if recovered:
            logger.warning(
                "Worker {} recovered {} stale job(s).",
                self.worker_id,
                len(recovered),
            )
        return recovered

    async def prune_expired_traces_once(self) -> int:
        """Clear ``raw_prompt_messages`` older than ``TRACE_RETENTION_DAYS`` in PostgreSQL.

        Returns:
            int: Number of expired trace rows pruned.
        """
        trace_repo = (
            self._trace_repository if self._trace_repository is not None else AgentTraceRepository()
        )
        async with self._session_factory() as session:
            pruned = await trace_repo.prune_expired_raw_prompts(
                session,
                retention_days=self._settings.trace_retention_days,
            )
            await session.commit()
        if pruned:
            logger.info(
                "Worker {} pruned raw_prompt_messages from {} expired trace(s).",
                self.worker_id,
                pruned,
            )
        return pruned

    async def poll_once(self) -> bool:
        """Attempt to claim at most one runnable job and schedule it without blocking the loop.

        Reserves global and (if available) ingestion semaphore slots before executing the
        atomic ``SKIP LOCKED`` claim query, immediately releasing unused slots when no matching
        job is found or when a non-ingestion job is claimed.

        Returns:
            bool: ``True`` if a job was claimed and scheduled, ``False`` if idle or at capacity.
        """
        if self._global_semaphore.locked():
            return False

        await self._global_semaphore.acquire()
        ingestion_reserved = False
        if not self._ingestion_semaphore.locked():
            await self._ingestion_semaphore.acquire()
            ingestion_reserved = True

        try:
            async with self._session_factory() as session:
                job = await self._repository.claim_next_job(
                    session,
                    worker_id=self.worker_id,
                    allow_ingestion=ingestion_reserved,
                )
                await session.commit()
        except Exception:
            if ingestion_reserved:
                self._ingestion_semaphore.release()
            self._global_semaphore.release()
            raise

        if job is None:
            if ingestion_reserved:
                self._ingestion_semaphore.release()
            self._global_semaphore.release()
            return False

        holds_ingestion_slot = False
        if is_ingestion_job_type(job.job_type):
            holds_ingestion_slot = ingestion_reserved
        elif ingestion_reserved:
            # Release the ingestion semaphore immediately when a non-ingestion job was claimed.
            self._ingestion_semaphore.release()

        task = asyncio.create_task(
            self._execute_claimed_job(job, holds_ingestion_slot=holds_ingestion_slot),
            name=f"scholia-job-{job.id}",
        )
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return True

    async def wait_for_active_jobs(self) -> None:
        """Await completion of all currently executing in-flight job tasks."""
        if self._active_tasks:
            await asyncio.gather(*list(self._active_tasks), return_exceptions=True)

    async def run(self, stop_event: asyncio.Event) -> None:
        """Execute the continuous polling and stale-recovery loop until ``stop_event`` is set.

        Args:
            stop_event (asyncio.Event): Shutdown signal event triggering graceful drain.
        """
        sweep_task = asyncio.create_task(
            self._stale_recovery_loop(stop_event),
            name=f"scholia-stale-sweep-{self.worker_id}",
        )
        prune_task: asyncio.Task[None] | None = None
        if self._trace_repository is not None and self._trace_prune_interval is not None:
            prune_task = asyncio.create_task(
                self._trace_retention_loop(stop_event),
                name=f"scholia-trace-prune-{self.worker_id}",
            )
        try:
            while not stop_event.is_set():
                try:
                    claimed = await self.poll_once()
                except Exception as exc:
                    logger.exception("Worker {} polling iteration failed: {}", self.worker_id, exc)
                    claimed = False

                if claimed:
                    # Immediately try claiming another job while concurrency slots remain open.
                    await asyncio.sleep(0)
                    continue

                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self._settings.worker_poll_interval_seconds,
                    )
                except TimeoutError:
                    continue
        finally:
            sweep_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweep_task
            if prune_task is not None:
                prune_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await prune_task
            await self.wait_for_active_jobs()

    async def _trace_retention_loop(self, stop_event: asyncio.Event) -> None:
        """Prune expired ``raw_prompt_messages`` on startup and periodically every 24h."""
        interval = self._trace_prune_interval or 86400.0
        while not stop_event.is_set():
            try:
                await self.prune_expired_traces_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "Worker {} trace retention sweep failed: {}",
                    self.worker_id,
                    exc,
                )

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except TimeoutError:
                continue

    async def _stale_recovery_loop(self, stop_event: asyncio.Event) -> None:
        """Periodically recover orphaned ``processing`` jobs whose heartbeat expired."""
        while not stop_event.is_set():
            try:
                await self.recover_stale_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "Worker {} stale recovery sweep failed: {}",
                    self.worker_id,
                    exc,
                )

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self._stale_sweep_interval)
            except TimeoutError:
                continue

    async def _heartbeat_loop(self, job: Job, done_event: asyncio.Event) -> None:
        """Refresh ``jobs.heartbeat_at`` until ``done_event`` signals handler completion."""
        while not done_event.is_set():
            try:
                await asyncio.wait_for(done_event.wait(), timeout=self._heartbeat_interval)
                return
            except TimeoutError:
                try:
                    async with self._session_factory() as session:
                        still_owned = await self._repository.touch_heartbeat(
                            session,
                            job_id=job.id,
                            worker_id=self.worker_id,
                        )
                        await session.commit()
                    if not still_owned:
                        logger.warning(
                            "Worker {} lost lease for job {} during heartbeat.",
                            self.worker_id,
                            job.id,
                        )
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "Worker {} failed to refresh heartbeat for job {}: {}",
                        self.worker_id,
                        job.id,
                        exc,
                    )

    async def _execute_claimed_job(self, job: Job, *, holds_ingestion_slot: bool) -> None:
        """Run a claimed job under heartbeat protection, error classification, and slot cleanup."""
        done_event = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(job, done_event),
            name=f"scholia-heartbeat-{job.id}",
        )
        bind_log_context(
            owner_id=str(job.owner_id),
            job_id=str(job.id),
            exam_id=str(job.exam_id) if job.exam_id is not None else None,
        )
        try:
            job_type = JobType(job.job_type)
            handler = self._handlers.get(job_type)
            if handler is None:
                raise JobExecutionError(
                    "unregistered_job_handler",
                    f"No worker handler is registered for job_type '{job.job_type}'.",
                    retryable=False,
                )

            context = JobContext(
                job=job,
                settings=self._settings,
                session_factory=self._session_factory,
                repository=self._repository,
                worker_id=self.worker_id,
            )
            await context.check_cancelled()
            result = await handler(context)
            await context.check_cancelled()

            async with self._session_factory() as session:
                await self._repository.mark_ready(
                    session,
                    job_id=job.id,
                    result_json=result,
                )
                await session.commit()
            logger.info("Worker {} completed job {} ({}).", self.worker_id, job.id, job.job_type)

        except JobCancelledError:
            async with self._session_factory() as session:
                await self._repository.mark_cancelled(session, job_id=job.id)
                await session.commit()
            logger.info("Worker {} cancelled job {} cooperatively.", self.worker_id, job.id)

        except JobExecutionError as exc:
            async with self._session_factory() as session:
                await self._repository.mark_failed_or_retry(
                    session,
                    job_id=job.id,
                    error_code=exc.error_code,
                    error_message=exc.detail,
                    retryable=exc.retryable,
                    backoff_seconds=self._retry_backoff_override,
                )
                await session.commit()
            logger.warning(
                "Worker {} failed job {} with error_code='{}' (retryable={}).",
                self.worker_id,
                job.id,
                exc.error_code,
                exc.retryable,
            )

        except ScholiaError as exc:
            retryable = is_retryable_error_code(exc.error_code)
            async with self._session_factory() as session:
                await self._repository.mark_failed_or_retry(
                    session,
                    job_id=job.id,
                    error_code=exc.error_code,
                    error_message=exc.detail,
                    retryable=retryable,
                    backoff_seconds=self._retry_backoff_override,
                )
                await session.commit()
            logger.warning(
                "Worker {} caught domain error '{}' on job {} (retryable={}).",
                self.worker_id,
                exc.error_code,
                job.id,
                retryable,
            )

        except Exception as exc:
            logger.exception(
                "Worker {} encountered unexpected error on job {}: {}",
                self.worker_id,
                job.id,
                exc,
            )
            async with self._session_factory() as session:
                await self._repository.mark_failed_or_retry(
                    session,
                    job_id=job.id,
                    error_code="unexpected_worker_error",
                    error_message=str(exc) or exc.__class__.__name__,
                    retryable=True,
                    backoff_seconds=self._retry_backoff_override,
                )
                await session.commit()

        finally:
            done_event.set()
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task
            clear_log_context()
            if holds_ingestion_slot:
                self._ingestion_semaphore.release()
            self._global_semaphore.release()
