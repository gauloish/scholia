"""Centralized FastAPI dependency accessors for settings, storage, database, and services."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.core.config import Settings, get_settings
from scholia.core.storage.local import LocalFilesystemStorage
from scholia.core.storage.protocol import StorageService
from scholia.modules.documents.repository import DocumentRepository
from scholia.modules.documents.service import DocumentService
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


def get_storage_service(request: Request) -> StorageService:
    """Resolve the active ``StorageService`` boundary from ``app.state`` (initializing lazily).

    Args:
        request (Request): Incoming FastAPI request object.

    Returns:
        StorageService: Active storage implementation (``LocalFilesystemStorage`` in runtime,
            or test double injected via ``create_app(..., storage_service=...)``).
    """
    storage: StorageService | None = getattr(request.app.state, "storage_service", None)
    if storage is None:
        settings = get_app_settings(request)
        storage = LocalFilesystemStorage(settings.storage_local_root)
        request.app.state.storage_service = storage
    return storage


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


def get_exam_service(
    storage: Annotated[StorageService, Depends(get_storage_service)],
) -> ExamService:
    """Instantiate ``ExamService`` wired with document blob GC and ``StorageService``.

    Args:
        storage (StorageService): Active object storage implementation for post-commit blob GC.

    Returns:
        ExamService: Exam CRUD and coverage service with safe cascade blob garbage collection.
    """
    return ExamService(
        document_repository=DocumentRepository(),
        storage=storage,
    )


def get_syllabus_service() -> SyllabusService:
    """Instantiate the default ``SyllabusService`` dependency for FastAPI syllabus endpoints.

    Returns:
        SyllabusService: Stateless hierarchical syllabus service backed by PostgreSQL repos.
    """
    return SyllabusService()


def get_document_service(
    storage: Annotated[StorageService, Depends(get_storage_service)],
) -> DocumentService:
    """Instantiate ``DocumentService`` wired with the configured ``StorageService`` boundary.

    Args:
        storage (StorageService): Active object storage implementation.

    Returns:
        DocumentService: Document upload, 2-level deduplication, and safe GC service.
    """
    return DocumentService(storage=storage)
