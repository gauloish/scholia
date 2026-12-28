"""Domain service orchestrating owner-scoped job queries, cancellation, and SSE snapshots."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.errors import ResourceNotFoundError
from scholia.core.schemas import PaginatedResponse
from scholia.db.base import JobStatus, JobType
from scholia.modules.jobs.repository import JobRepository
from scholia.modules.jobs.schemas import (
    AgentExecutionTraceRead,
    JobEventPayload,
    JobRead,
)


class JobService:
    """Application service coordinating job persistence, owner isolation, and cancellation."""

    def __init__(self, repository: JobRepository | None = None) -> None:
        """Initialize the job service.

        Args:
            repository (JobRepository | None, optional): Repository override for tests.
                Defaults to a fresh ``JobRepository``.
        """
        self._repository = repository if repository is not None else JobRepository()

    async def enqueue_job(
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
        commit: bool = True,
    ) -> JobRead:
        """Create and enqueue a new asynchronous job row, broadcasting its initial event.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Tenant owner identifier.
            job_type (JobType): Canonical worker pipeline type.
            exam_id (UUID | None, optional): Optional associated exam identifier.
            payload_json (dict[str, Any] | None, optional): Structured input payload.
            priority (int, optional): Scheduling priority (higher runs first). Defaults to ``0``.
            max_attempts (int, optional): Maximum retry attempts. Defaults to ``3``.
            stage_code (str | None, optional): Initial stage identifier. Defaults to ``"queued"``.
            stage_message (str | None, optional): Optional human-readable initial message.
            commit (bool, optional): Whether to commit the session immediately.
                Defaults to ``True``.

        Returns:
            JobRead: Serialized job representation of the newly enqueued row.
        """
        job = await self._repository.create_job(
            session,
            owner_id=owner_id,
            job_type=job_type,
            exam_id=exam_id,
            payload_json=payload_json,
            priority=priority,
            max_attempts=max_attempts,
            stage_code=stage_code,
            stage_message=stage_message,
        )
        if commit:
            await session.commit()
        return JobRead.model_validate(job)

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
    ) -> PaginatedResponse[JobRead]:
        """Return a paginated list of jobs belonging strictly to ``owner_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID | None, optional): Optional exam UUID filter.
            status (JobStatus | None, optional): Optional lifecycle status filter.
            job_type (JobType | None, optional): Optional pipeline type filter.
            page (int, optional): 1-based page number. Defaults to ``1``.
            page_size (int, optional): Page size limit (``1..100``). Defaults to ``20``.

        Returns:
            PaginatedResponse[JobRead]: Paginated envelope of owner-scoped job summaries.
        """
        rows, total = await self._repository.list_jobs(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            status=status,
            job_type=job_type,
            page=page,
            page_size=page_size,
        )
        return PaginatedResponse.create(
            items=[JobRead.model_validate(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def get_job(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> JobRead:
        """Fetch full job details scoped to ``owner_id``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            job_id (UUID): Target job UUID.

        Returns:
            JobRead: Complete persistent state of the requested job.

        Raises:
            ResourceNotFoundError: If ``job_id`` does not exist or belongs to another owner.
        """
        job = await self._repository.get_by_id(session, owner_id=owner_id, job_id=job_id)
        if job is None:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")
        return JobRead.model_validate(job)

    async def get_job_snapshot(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> JobEventPayload:
        """Fetch a compact event snapshot of a job for SSE handshake validation.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            job_id (UUID): Target job UUID.

        Returns:
            JobEventPayload: Compact event snapshot representing current database state.

        Raises:
            ResourceNotFoundError: If ``job_id`` does not exist or belongs to another owner.
        """
        job = await self._repository.get_by_id(session, owner_id=owner_id, job_id=job_id)
        if job is None:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")
        return JobEventPayload.from_job(job)

    async def cancel_job(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> JobRead:
        """Cancel a ``pending`` job immediately or request cooperative cancellation if running.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            job_id (UUID): Target job UUID.

        Returns:
            JobRead: Updated job state after committing the cancellation request.

        Raises:
            ResourceNotFoundError: If ``job_id`` does not exist or belongs to another owner.
            InvalidStateTransitionError: If the job is already in a terminal status.
        """
        job = await self._repository.request_cancel(session, owner_id=owner_id, job_id=job_id)
        await session.commit()
        return JobRead.model_validate(job)

    async def list_job_traces(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        job_id: UUID,
    ) -> list[AgentExecutionTraceRead]:
        """Return ordered agent execution trace steps for an owner-scoped job.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            job_id (UUID): Parent job UUID.

        Returns:
            list[AgentExecutionTraceRead]: Chronologically ordered trace steps for ``job_id``.

        Raises:
            ResourceNotFoundError: If ``job_id`` does not exist or belongs to another owner.
        """
        job = await self._repository.get_by_id(session, owner_id=owner_id, job_id=job_id)
        if job is None:
            raise ResourceNotFoundError(f"Job '{job_id}' was not found.")

        traces = await self._repository.list_traces(session, owner_id=owner_id, job_id=job_id)
        return [AgentExecutionTraceRead.model_validate(trace) for trace in traces]
