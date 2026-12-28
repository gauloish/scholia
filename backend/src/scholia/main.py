"""FastAPI application factory, correlation middleware, and system endpoints."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.middleware.base import BaseHTTPMiddleware

from scholia import __version__
from scholia.ai.embeddings.guard import EmbeddingConfigGuard
from scholia.ai.embeddings.litellm_embeddings import LiteLLMEmbeddingService
from scholia.ai.embeddings.protocol import EmbeddingService
from scholia.ai.retrieval.protocol import VectorStore
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.core.auth import CurrentUserId
from scholia.core.config import AppEnv, Settings, get_settings
from scholia.core.dependencies import get_app_settings
from scholia.core.errors import ProblemDetail, register_exception_handlers
from scholia.core.logging import bind_log_context, clear_log_context, configure_logging
from scholia.core.storage.protocol import StorageService
from scholia.db.base import JobType
from scholia.db.session import (
    check_database_health,
    create_async_engine_from_settings,
    create_session_factory,
    get_db_session,
)
from scholia.modules.analytics.router import router as analytics_router
from scholia.modules.documents.router import router as documents_router
from scholia.modules.exams.router import router as exams_router
from scholia.modules.jobs.broker import JobEventBroker
from scholia.modules.jobs.repository import JobRepository
from scholia.modules.jobs.router import router as jobs_router
from scholia.modules.jobs.schemas import JobRead
from scholia.modules.past_questions.router import router as past_questions_router
from scholia.modules.simulations.router import router as simulations_router
from scholia.modules.syllabus.router import router as syllabus_router

ComponentHealth = Literal[
    "ok",
    "not_configured",
    "degraded",
    "error",
    "embedding_config_mismatch",
]


class HealthChecks(BaseModel):
    """Per-dependency health summary reported by ``GET /api/v1/health``.

    Attributes:
        database (ComponentHealth): PostgreSQL connectivity status.
        qdrant (ComponentHealth): Qdrant connectivity status.
        embedding_config (ComponentHealth): ``system_embedding_config`` alignment status.
    """

    database: ComponentHealth
    qdrant: ComponentHealth
    embedding_config: ComponentHealth


class HealthResponse(BaseModel):
    """Canonical health check response payload for local orchestration and monitoring.

    Attributes:
        status (Literal["ok", "degraded"]): Aggregated service readiness status.
        version (str): Running application SemVer/ZeroVer string.
        environment (AppEnv): Active runtime environment profile.
        checks (HealthChecks): Individual dependency readiness flags.
    """

    status: Literal["ok", "degraded"]
    version: str
    environment: AppEnv
    checks: HealthChecks


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Bind per-request correlation IDs into Loguru ``contextvars`` and response headers."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Propagate or generate ``X-Request-ID`` around each HTTP request lifecycle.

        Args:
            request (Request): Incoming HTTP request.
            call_next (Callable[[Request], Awaitable[Response]]): Downstream ASGI handler.

        Returns:
            Response: HTTP response carrying the correlated ``X-Request-ID`` header.
        """
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        settings = get_app_settings(request)
        bind_log_context(
            request_id=request_id,
            owner_id=str(settings.default_local_user_id),
        )
        try:
            response = await call_next(request)
        finally:
            clear_log_context()

        response.headers["X-Request-ID"] = request_id
        return response


def _build_system_router() -> APIRouter:
    """Create the versioned system router exposing health diagnostics and reindexing.

    Returns:
        APIRouter: Router mounted under ``settings.api_v1_prefix``.
    """
    router = APIRouter(tags=["system"])
    embedding_guard = EmbeddingConfigGuard()
    job_repository = JobRepository()

    @router.get(
        "/health",
        operation_id="getHealth",
        response_model=HealthResponse,
        responses={503: {"model": ProblemDetail}},
        summary="Check API and dependency health",
    )
    async def get_health(
        request: Request,
        _owner_id: CurrentUserId,
    ) -> HealthResponse:
        """Return API readiness metadata and live dependency health probes.

        Args:
            request (Request): Current FastAPI request providing app state settings.
            _owner_id (CurrentUserId): Resolved local/authenticated owner identity.

        Returns:
            HealthResponse: Structured health payload including version and dependency flags.
        """
        settings = get_app_settings(request)
        db_engine: AsyncEngine | None = getattr(request.app.state, "db_engine", None)
        session_factory: async_sessionmaker[AsyncSession] | None = getattr(
            request.app.state,
            "session_factory",
            None,
        )
        vector_store: VectorStore | None = getattr(request.app.state, "vector_store", None)

        db_status: ComponentHealth = "not_configured"
        qdrant_status: ComponentHealth = "not_configured"
        embedding_status: ComponentHealth = "not_configured"
        overall_status: Literal["ok", "degraded"] = "ok"

        if db_engine is not None:
            is_healthy = await check_database_health(db_engine)
            db_status = "ok" if is_healthy else "error"
            if not is_healthy:
                overall_status = "degraded"

        if vector_store is not None:
            qdrant_healthy = await vector_store.health_check()
            qdrant_status = "ok" if qdrant_healthy else "error"
            if not qdrant_healthy:
                overall_status = "degraded"

        if session_factory is not None:
            try:
                async with session_factory() as session:
                    cfg_status = await embedding_guard.get_status(session, settings)
                if cfg_status.aligned:
                    embedding_status = "ok"
                else:
                    embedding_status = "embedding_config_mismatch"
                    overall_status = "degraded"
            except Exception as exc:
                logger.warning("Embedding config health check failed: {}", exc)
                embedding_status = "error"
                overall_status = "degraded"

        return HealthResponse(
            status=overall_status,
            version=__version__,
            environment=settings.app_env,
            checks=HealthChecks(
                database=db_status,
                qdrant=qdrant_status,
                embedding_config=embedding_status,
            ),
        )

    @router.post(
        "/system/reindex-embeddings",
        operation_id="reindexEmbeddings",
        status_code=status.HTTP_202_ACCEPTED,
        response_model=JobRead,
        responses={503: {"model": ProblemDetail}},
        summary="Enqueue full vector reindexing after an embedding model change",
    )
    async def reindex_embeddings(
        owner_id: CurrentUserId,
        session: Annotated[AsyncSession, Depends(get_db_session)],
        settings: Annotated[Settings, Depends(get_app_settings)],
    ) -> JobRead:
        """Enqueue a ``reindex_embeddings`` worker job rebuilding Qdrant from PostgreSQL.

        Args:
            owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
            session (AsyncSession): Request-scoped async PostgreSQL session.
            settings (Settings): Active runtime settings providing target model and retries.

        Returns:
            JobRead: Newly created ``reindex_embeddings`` job record (``202 Accepted``).
        """
        job = await job_repository.create_job(
            session,
            owner_id=owner_id,
            exam_id=None,
            job_type=JobType.REINDEX_EMBEDDINGS,
            payload_json={
                "embedding_model": settings.embedding_model,
                "embedding_dimensions": settings.embedding_dimensions,
                "qdrant_collection_name": settings.qdrant_collection_name,
            },
            max_attempts=settings.job_default_max_attempts,
            stage_code="queued",
            stage_message="Reindexação de embeddings enfileirada.",
        )
        await session.commit()
        return JobRead.model_validate(job)

    return router


def create_app(
    settings: Settings | None = None,
    *,
    enable_db: bool | None = None,
    enable_qdrant: bool | None = None,
    storage_service: StorageService | None = None,
    vector_store: VectorStore | None = None,
    embedding_service: EmbeddingService | None = None,
) -> FastAPI:
    """Build and configure a FastAPI application instance.

    Args:
        settings (Settings | None, optional): Explicit configuration override (primarily for
            testing and OpenAPI export). Defaults to ``None`` (loads via ``get_settings()``).
        enable_db (bool | None, optional): Whether to initialize the async PostgreSQL engine
            inside the ASGI lifespan. Defaults to ``True`` when ``app_env != "test"``.
        enable_qdrant (bool | None, optional): Whether to initialize the Qdrant vector store
            inside the ASGI lifespan. Defaults to ``True`` when ``app_env != "test"`` or when
            an explicit ``vector_store`` instance is provided.
        storage_service (StorageService | None, optional): Explicit ``StorageService`` boundary
            override (e.g., ``InMemoryStorageService`` in tests). Defaults to ``None`` (lazily
            initializes ``LocalFilesystemStorage`` on first access).
        vector_store (VectorStore | None, optional): Explicit ``VectorStore`` boundary override
            (e.g., ``QdrantVectorStore(client=QdrantClient(":memory:"))`` in tests).
        embedding_service (EmbeddingService | None, optional): Explicit ``EmbeddingService``
            override (e.g., ``FakeEmbeddingService`` in tests).

    Returns:
        FastAPI: Fully configured FastAPI instance with CORS, logging, and error handlers.
    """
    resolved_settings = settings if settings is not None else get_settings()
    should_enable_db = resolved_settings.app_env != "test" if enable_db is None else enable_db
    should_enable_qdrant = (
        resolved_settings.app_env != "test" if enable_qdrant is None else enable_qdrant
    ) or (vector_store is not None)

    configure_logging(
        log_level=resolved_settings.log_level,
        log_format=resolved_settings.log_format,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        """Manage database, Qdrant, embedding config guard, and SSE broker lifecycles."""
        broker: JobEventBroker = application.state.job_event_broker
        created_qdrant_store: QdrantVectorStore | None = None
        embedding_guard = EmbeddingConfigGuard()

        if should_enable_qdrant and application.state.vector_store is None:
            created_qdrant_store = QdrantVectorStore.from_settings(resolved_settings)
            application.state.vector_store = created_qdrant_store

        if should_enable_db:
            engine = create_async_engine_from_settings(resolved_settings)
            session_factory = create_session_factory(engine)
            application.state.db_engine = engine
            application.state.session_factory = session_factory

            if resolved_settings.app_env != "test" and application.state.embedding_service is None:
                application.state.embedding_service = LiteLLMEmbeddingService(
                    settings=resolved_settings,
                    session_factory=session_factory,
                )

            try:
                async with session_factory() as session:
                    cfg_status = await embedding_guard.initialize_or_check(
                        session,
                        resolved_settings,
                    )
                    await session.commit()
                if not cfg_status.aligned:
                    logger.critical(
                        "Embedding configuration mismatch detected at startup; "
                        "reindex required: {}",
                        cfg_status.mismatch_meta(),
                    )
                elif application.state.vector_store is not None:
                    try:
                        await application.state.vector_store.ensure_collection(
                            resolved_settings.embedding_dimensions
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not verify Qdrant collection '{}' on startup: {}",
                            resolved_settings.qdrant_collection_name,
                            exc,
                        )
            except Exception as exc:
                logger.warning(
                    "Skipping startup embedding_config initialization check due to DB error: {}",
                    exc,
                )

            await broker.start()
        try:
            yield
        finally:
            await broker.stop()
            if created_qdrant_store is not None:
                created_qdrant_store.close()
            engine_to_close: AsyncEngine | None = getattr(application.state, "db_engine", None)
            if engine_to_close is not None and should_enable_db:
                await engine_to_close.dispose()

    app = FastAPI(
        title="Scholia API",
        version=__version__,
        description=(
            "Agentic study preparation API with verifiable bibliographic scholia, "
            "hybrid RAG retrieval, and asynchronous job orchestration."
        ),
        openapi_url=f"{resolved_settings.api_v1_prefix}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.db_engine = None
    app.state.session_factory = None
    app.state.storage_service = storage_service
    app.state.vector_store = vector_store
    app.state.embedding_service = embedding_service
    app.state.job_event_broker = JobEventBroker(resolved_settings.database_url)

    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_exception_handlers(app)
    app.include_router(_build_system_router(), prefix=resolved_settings.api_v1_prefix)
    app.include_router(exams_router, prefix=resolved_settings.api_v1_prefix)
    app.include_router(syllabus_router, prefix=resolved_settings.api_v1_prefix)
    app.include_router(documents_router, prefix=resolved_settings.api_v1_prefix)
    app.include_router(past_questions_router, prefix=resolved_settings.api_v1_prefix)
    app.include_router(simulations_router, prefix=resolved_settings.api_v1_prefix)
    app.include_router(analytics_router, prefix=resolved_settings.api_v1_prefix)
    app.include_router(jobs_router, prefix=resolved_settings.api_v1_prefix)

    return app
