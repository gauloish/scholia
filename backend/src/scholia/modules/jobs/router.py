"""FastAPI router exposing async jobs REST endpoints, trace inspection, and SSE streaming.

Implements Section 2.8 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.auth import CurrentUserId
from scholia.core.config import Settings
from scholia.core.dependencies import (
    get_app_settings,
    get_job_event_broker,
    get_job_service,
    get_optional_session_factory,
)
from scholia.core.errors import ProblemDetail
from scholia.core.schemas import PaginatedResponse
from scholia.db.base import JobStatus, JobType
from scholia.db.session import get_db_session
from scholia.modules.jobs.broker import (
    SSE_KEEPALIVE_FRAME,
    JobEventBroker,
    format_sse_event,
    sse_event_name_for_status,
)
from scholia.modules.jobs.schemas import (
    AgentExecutionTraceRead,
    JobEventPayload,
    JobRead,
)
from scholia.modules.jobs.service import JobService

router = APIRouter(prefix="/jobs", tags=["jobs"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
JobServiceDep = Annotated[JobService, Depends(get_job_service)]
JobEventBrokerDep = Annotated[JobEventBroker, Depends(get_job_event_broker)]
AppSettingsDep = Annotated[Settings, Depends(get_app_settings)]


@router.get(
    "",
    operation_id="listJobs",
    response_model=PaginatedResponse[JobRead],
    summary="List asynchronous jobs",
)
async def list_jobs(
    owner_id: CurrentUserId,
    session: DbSession,
    job_service: JobServiceDep,
    exam_id: Annotated[UUID | None, Query()] = None,
    job_status: Annotated[JobStatus | None, Query(alias="status")] = None,
    job_type: Annotated[JobType | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[JobRead]:
    """Return a paginated list of owner-scoped jobs filterable by exam, status, and type.

    Args:
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        job_service (JobServiceDep): Domain job service.
        exam_id (UUID | None, optional): Filter jobs linked to a specific exam.
        job_status (JobStatus | None, optional): Filter jobs by lifecycle status (query ``status``).
        job_type (JobType | None, optional): Filter jobs by pipeline type.
        page (int, optional): 1-based page number (``>= 1``). Defaults to ``1``.
        page_size (int, optional): Items per page (``1..100``). Defaults to ``20``.

    Returns:
        PaginatedResponse[JobRead]: Paginated list of matching job records.
    """
    return await job_service.list_jobs(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        status=job_status,
        job_type=job_type,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{job_id}",
    operation_id="getJob",
    response_model=JobRead,
    responses={404: {"model": ProblemDetail}},
    summary="Get asynchronous job details",
)
async def get_job(
    job_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    job_service: JobServiceDep,
) -> JobRead:
    """Return full persistent state for a single owner-scoped asynchronous job.

    Args:
        job_id (UUID): Target job UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        job_service (JobServiceDep): Domain job service.

    Returns:
        JobRead: Full job state used for initial hydration and REST fallback polling.
    """
    return await job_service.get_job(session, owner_id=owner_id, job_id=job_id)


@router.post(
    "/{job_id}/cancel",
    operation_id="cancelJob",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobRead,
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
    },
    summary="Cancel or request cancellation of an asynchronous job",
)
async def cancel_job(
    job_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    job_service: JobServiceDep,
) -> JobRead:
    """Cancel a pending job immediately or request cooperative cancellation of a running job.

    Args:
        job_id (UUID): Target job UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        job_service (JobServiceDep): Domain job service.

    Returns:
        JobRead: Updated job state reflecting immediate cancellation or pending cooperative stop.
    """
    return await job_service.cancel_job(session, owner_id=owner_id, job_id=job_id)


@router.get(
    "/{job_id}/traces",
    operation_id="listJobTraces",
    response_model=list[AgentExecutionTraceRead],
    responses={404: {"model": ProblemDetail}},
    summary="List ordered agent execution traces for a job",
)
async def list_job_traces(
    job_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    job_service: JobServiceDep,
) -> list[AgentExecutionTraceRead]:
    """Return ordered ``agent_execution_traces`` steps captured for an owner-scoped job.

    Args:
        job_id (UUID): Parent job UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        job_service (JobServiceDep): Domain job service.

    Returns:
        list[AgentExecutionTraceRead]: Ordered trace steps including retrieved chunks and verdicts.
    """
    return await job_service.list_job_traces(session, owner_id=owner_id, job_id=job_id)


async def _load_snapshot_short_lived(
    request: Request,
    *,
    job_service: JobService,
    owner_id: UUID,
    job_id: UUID,
) -> JobEventPayload:
    """Load a job snapshot using a short-lived DB session so SSE never pins a pool connection."""
    session_factory = get_optional_session_factory(request)
    if session_factory is None:
        # Allows unit tests to inject a stub JobService without initializing a PostgreSQL pool.
        return await job_service.get_job_snapshot(
            None,  # type: ignore[arg-type]
            owner_id=owner_id,
            job_id=job_id,
        )

    async with session_factory() as session:
        return await job_service.get_job_snapshot(session, owner_id=owner_id, job_id=job_id)


@router.get(
    "/{job_id}/events",
    operation_id="streamJobEvents",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-Sent Events stream of job progress and terminal updates.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        404: {"model": ProblemDetail},
    },
    summary="Stream real-time job progress events over SSE",
)
async def stream_job_events(
    job_id: UUID,
    request: Request,
    owner_id: CurrentUserId,
    job_service: JobServiceDep,
    broker: JobEventBrokerDep,
    settings: AppSettingsDep,
) -> StreamingResponse:
    """Stream an initial ``snapshot`` followed by live ``LISTEN/NOTIFY`` SSE job events.

    Validates job existence and ``owner_id`` before opening the stream (returning RFC 9457
    ``404`` otherwise), avoids pinning a PostgreSQL pool connection for the stream lifetime,
    and closes automatically once a terminal status (``ready``, ``failed``, ``cancelled``) is sent.

    Args:
        job_id (UUID): Target job UUID to observe.
        request (Request): Incoming FastAPI request for disconnect detection and app state access.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        job_service (JobServiceDep): Domain job service used for initial/post-subscribe snapshots.
        broker (JobEventBrokerDep): Process-wide ``LISTEN/NOTIFY`` fan-out broker.
        settings (AppSettingsDep): Application settings supplying ``sse_keepalive_seconds``.

    Returns:
        StreamingResponse: ``text/event-stream`` response delivering ``snapshot``, ``progress``,
            ``ready``, ``failed``, ``cancelled``, and ``: ping`` keep-alive frames.
    """
    initial_snapshot = await _load_snapshot_short_lived(
        request,
        job_service=job_service,
        owner_id=owner_id,
        job_id=job_id,
    )
    keepalive_seconds = float(settings.sse_keepalive_seconds)

    async def event_stream() -> AsyncIterator[str]:
        if initial_snapshot.is_terminal:
            yield format_sse_event("snapshot", initial_snapshot)
            return

        # Subscribe before refreshing the DB snapshot so no NOTIFY can slip between read and listen.
        async with broker.subscribe(job_id) as queue:
            snapshot = await _load_snapshot_short_lived(
                request,
                job_service=job_service,
                owner_id=owner_id,
                job_id=job_id,
            )
            yield format_sse_event("snapshot", snapshot)
            if snapshot.is_terminal:
                return

            while True:
                if await request.is_disconnected():
                    return
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=keepalive_seconds)
                except TimeoutError:
                    yield SSE_KEEPALIVE_FRAME
                    continue

                if event.owner_id != owner_id:
                    continue

                yield format_sse_event(sse_event_name_for_status(event.status), event)
                if event.is_terminal:
                    return

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
