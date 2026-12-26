"""FastAPI application factory, correlation middleware, and system health endpoint."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware

from scholia import __version__
from scholia.core.auth import CurrentUserId
from scholia.core.config import AppEnv, Settings, get_settings
from scholia.core.dependencies import get_app_settings
from scholia.core.errors import ProblemDetail, register_exception_handlers
from scholia.core.logging import bind_log_context, clear_log_context, configure_logging

ComponentHealth = Literal["ok", "not_configured", "degraded", "error"]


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
    """Create the versioned system router exposing health diagnostics.

    Returns:
        APIRouter: Router mounted under ``settings.api_v1_prefix``.
    """
    router = APIRouter(tags=["system"])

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
        """Return API readiness metadata and dependency health probes.

        Args:
            request (Request): Current FastAPI request providing app state settings.
            _owner_id (CurrentUserId): Resolved local/authenticated owner identity.

        Returns:
            HealthResponse: Structured health payload including version and dependency flags.
        """
        settings = get_app_settings(request)
        # NOTE: Live PostgreSQL and Qdrant probes are wired in PR-03 and PR-08 respectively.
        return HealthResponse(
            status="ok",
            version=__version__,
            environment=settings.app_env,
            checks=HealthChecks(
                database="not_configured",
                qdrant="not_configured",
                embedding_config="not_configured",
            ),
        )

    return router


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure a FastAPI application instance.

    Args:
        settings (Settings | None, optional): Explicit configuration override (primarily for
            testing and OpenAPI export). Defaults to ``None`` (loads via ``get_settings()``).

    Returns:
        FastAPI: Fully configured FastAPI instance with CORS, logging, and error handlers.
    """
    resolved_settings = settings if settings is not None else get_settings()
    configure_logging(
        log_level=resolved_settings.log_level,
        log_format=resolved_settings.log_format,
    )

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
    )
    app.state.settings = resolved_settings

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

    return app
