"""Centralized FastAPI dependency accessors for settings, database, and domain services."""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.core.config import Settings, get_settings
from scholia.modules.exams.service import ExamService
from scholia.modules.jobs.broker import JobEventBroker
from scholia.modules.jobs.service import JobService
from scholia.modules.syllabus.service import SyllabusService


def get_app_settings(request: Request) -> Settings:
    """Resolve the active ``Settings`` instance attached to the FastAPI application state.

    Args:
        request (Request): Incoming FastAPI request object.

    Returns:
        Settings: Application configuration attached during ``create_app`` (or cached default).
    """
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings is not None:
        return settings
    return get_settings()


def get_optional_session_factory(
    request: Request,
) -> async_sessionmaker[AsyncSession] | None:
    """Return the SQLAlchemy async session factory from ``app.state`` if initialized.

    Args:
        request (Request): Incoming FastAPI request object.

    Returns:
        async_sessionmaker[AsyncSession] | None: Session factory when database lifespan is active,
            or ``None`` in database-free unit tests.
    """
    factory: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state,
        "session_factory",
        None,
    )
    return factory


def get_job_event_broker(request: Request) -> JobEventBroker:
    """Resolve the process-wide ``JobEventBroker`` attached to FastAPI application state.

    Args:
        request (Request): Incoming FastAPI request object.

    Returns:
        JobEventBroker: Active ``LISTEN/NOTIFY`` fan-out broker instance.

    Raises:
        RuntimeError: If ``job_event_broker`` was not initialized on ``app.state``.
    """
    broker: JobEventBroker | None = getattr(request.app.state, "job_event_broker", None)
    if broker is None:
        raise RuntimeError("JobEventBroker is not initialized on FastAPI app state.")
    return broker


def get_job_service() -> JobService:
    """Instantiate the default ``JobService`` dependency for FastAPI job endpoints.

    Returns:
        JobService: Stateless job orchestration service backed by ``JobRepository``.
    """
    return JobService()


def get_exam_service() -> ExamService:
    """Instantiate the default ``ExamService`` dependency for FastAPI exam endpoints.

    Returns:
        ExamService: Stateless exam CRUD and coverage service backed by ``ExamRepository``.
    """
    return ExamService()


def get_syllabus_service() -> SyllabusService:
    """Instantiate the default ``SyllabusService`` dependency for FastAPI syllabus endpoints.

    Returns:
        SyllabusService: Stateless hierarchical syllabus service backed by PostgreSQL repos.
    """
    return SyllabusService()
