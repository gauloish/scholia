"""Centralized FastAPI dependency accessors for settings, storage, database, and services."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.ai.embeddings.guard import EmbeddingConfigGuard
from scholia.ai.embeddings.protocol import EmbeddingService
from scholia.ai.llm.budget import BudgetGuard
from scholia.ai.retrieval.protocol import VectorStore
from scholia.core.config import Settings, get_settings
from scholia.core.storage.local import LocalFilesystemStorage
from scholia.core.storage.protocol import StorageService
from scholia.modules.analytics.service import AnalyticsService
from scholia.modules.documents.repository import DocumentRepository
from scholia.modules.documents.service import DocumentService
from scholia.modules.exams.service import ExamService
from scholia.modules.jobs.broker import JobEventBroker
from scholia.modules.jobs.service import JobService
from scholia.modules.past_questions.service import PastQuestionService
from scholia.modules.simulations.service import SimulationService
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


def get_optional_vector_store(request: Request) -> VectorStore | None:
    """Return the active ``VectorStore`` attached to ``app.state``, if configured.

    Args:
        request (Request): Incoming FastAPI request object.

    Returns:
        VectorStore | None: Active ``VectorStore`` implementation (``QdrantVectorStore`` or
            in-memory test double), or ``None`` when Qdrant is disabled in tests.
    """
    store: VectorStore | None = getattr(request.app.state, "vector_store", None)
    return store


def get_optional_embedding_service(request: Request) -> EmbeddingService | None:
    """Return the active ``EmbeddingService`` attached to ``app.state``, if configured.

    Args:
        request (Request): Incoming FastAPI request object.

    Returns:
        EmbeddingService | None: Active dense embedding provider, or ``None`` when disabled.
    """
    embedder: EmbeddingService | None = getattr(request.app.state, "embedding_service", None)
    return embedder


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
    vector_store: Annotated[VectorStore | None, Depends(get_optional_vector_store)],
) -> ExamService:
    """Instantiate ``ExamService`` wired with blob GC, ``StorageService``, and ``VectorStore``.

    Args:
        storage (StorageService): Active object storage implementation for post-commit blob GC.
        vector_store (VectorStore | None): Optional vector store boundary for exam vector purge.

    Returns:
        ExamService: Exam CRUD and coverage service with safe cascade cleanup.
    """
    return ExamService(
        document_repository=DocumentRepository(),
        storage=storage,
        vector_store=vector_store,
    )


def get_syllabus_service(
    vector_store: Annotated[VectorStore | None, Depends(get_optional_vector_store)],
    embedding_service: Annotated[EmbeddingService | None, Depends(get_optional_embedding_service)],
) -> SyllabusService:
    """Instantiate ``SyllabusService`` wired with optional vector and embedding boundaries.

    Args:
        vector_store (VectorStore | None): Optional vector store for topic indexing and purge.
        embedding_service (EmbeddingService | None): Optional dense embedder for manual topics.

    Returns:
        SyllabusService: Hierarchical syllabus service backed by PostgreSQL repos and Qdrant.
    """
    return SyllabusService(
        vector_store=vector_store,
        embedding_service=embedding_service,
    )


def get_document_service(
    storage: Annotated[StorageService, Depends(get_storage_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    vector_store: Annotated[VectorStore | None, Depends(get_optional_vector_store)],
) -> DocumentService:
    """Instantiate ``DocumentService`` wired with storage, vector store, and embedding guard.

    Args:
        storage (StorageService): Active object storage implementation.
        settings (Settings): Active runtime settings for embedding config alignment checks.
        vector_store (VectorStore | None): Optional vector store for payload sync and purges.

    Returns:
        DocumentService: Document upload, 2-level deduplication, guard, and safe GC service.
    """
    return DocumentService(
        storage=storage,
        vector_store=vector_store,
        embedding_guard=EmbeddingConfigGuard(),
        settings=settings,
    )


def get_past_question_service(
    vector_store: Annotated[VectorStore | None, Depends(get_optional_vector_store)],
    embedding_service: Annotated[EmbeddingService | None, Depends(get_optional_embedding_service)],
) -> PastQuestionService:
    """Instantiate ``PastQuestionService`` wired with optional vector and embedding boundaries.

    Args:
        vector_store (VectorStore | None): Optional vector store for immediate curation sync.
        embedding_service (EmbeddingService | None): Optional dense embedder for stem/option edits.

    Returns:
        PastQuestionService: Owner-scoped past-exam question curation service.
    """
    return PastQuestionService(
        vector_store=vector_store,
        embedding_service=embedding_service,
    )


def get_simulation_service(
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> SimulationService:
    """Instantiate ``SimulationService`` wired with budget and embedding compatibility guards.

    Args:
        settings (Settings): Active runtime settings for daily spend caps and embedding checks.

    Returns:
        SimulationService: Simulation lifecycle, pre-validation, grading, and scholia service.
    """
    return SimulationService(
        budget_guard=BudgetGuard(
            daily_cap_usd=settings.max_daily_cost_usd,
            job_cap_usd=settings.max_cost_usd_per_job,
        ),
        embedding_guard=EmbeddingConfigGuard(),
        settings=settings,
    )


def get_analytics_service() -> AnalyticsService:
    """Instantiate ``AnalyticsService`` for syllabus rollups and LLM cost reporting.

    Returns:
        AnalyticsService: Stateless domain service backed by SQLAlchemy repositories.
    """
    return AnalyticsService()
