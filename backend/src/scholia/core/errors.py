"""RFC 9457 Problem Details schemas, domain exceptions, and FastAPI error handlers.

Implements the canonical error contract specified in
``docs/specs/04-api-and-frontend-contract.md`` (Section 1).
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from scholia.core.logging import request_id_var

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_TYPE_BASE = "https://scholia.local/errors"


class ProblemDetail(BaseModel):
    """Canonical RFC 9457 error response body emitted by all API error handlers.

    Attributes:
        type (str): Stable URI identifying the problem type.
        title (str): Short human-readable summary of the error class.
        status (int): HTTP status code mirrored in the response header.
        detail (str): Specific explanation of this occurrence.
        error_code (str): Machine-readable snake_case domain error identifier.
        instance (str): Request path where the error occurred.
        request_id (str | None): Correlation UUID attached to the request context.
        meta (dict[str, Any]): Optional structured metadata (e.g., ``uncovered_topic_ids``).
    """

    type: str
    title: str
    status: int
    detail: str
    error_code: str
    instance: str
    request_id: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class ScholiaError(Exception):
    """Base domain exception translated automatically into an RFC 9457 HTTP response.

    Attributes:
        status_code (int): HTTP status code returned to the client.
        error_code (str): Canonical snake_case error identifier.
        title (str): Short human-readable error class title.
        detail (str): Specific message explaining why the request failed.
        meta (dict[str, Any]): Additional structured context serialized under ``meta``.
    """

    status_code: int = status.HTTP_400_BAD_REQUEST
    error_code: str = "domain_error"
    title: str = "Domain Error"

    def __init__(
        self,
        detail: str,
        *,
        meta: dict[str, Any] | None = None,
        status_code: int | None = None,
        error_code: str | None = None,
        title: str | None = None,
    ) -> None:
        """Initialize a structured domain error.

        Args:
            detail (str): Human-readable explanation of the failure.
            meta (dict[str, Any] | None, optional): Extra structured fields. Defaults to ``None``.
            status_code (int | None, optional): Override HTTP status code. Defaults to class value.
            error_code (str | None, optional): Override canonical error code.
            title (str | None, optional): Override error title.
        """
        super().__init__(detail)
        self.detail = detail
        self.meta: dict[str, Any] = meta or {}
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        if title is not None:
            self.title = title


class InvalidStateTransitionError(ScholiaError):
    """Raised when an entity operation violates its allowed lifecycle state machine."""

    status_code = status.HTTP_400_BAD_REQUEST
    error_code = "invalid_state_transition"
    title = "Invalid State Transition"


class InvalidPageRangeError(ScholiaError):
    """Raised when ``page_range_start`` / ``page_range_end`` are out of bounds or inverted."""

    status_code = status.HTTP_400_BAD_REQUEST
    error_code = "invalid_page_range"
    title = "Invalid Page Range"


class ResourceNotFoundError(ScholiaError):
    """Raised when a requested resource does not exist or belongs to another owner."""

    status_code = status.HTTP_404_NOT_FOUND
    error_code = "resource_not_found"
    title = "Resource Not Found"


class DuplicateDocumentError(ScholiaError):
    """Raised when a file with the same SHA-256 already exists in the target exam."""

    status_code = status.HTTP_409_CONFLICT
    error_code = "duplicate_document_in_exam"
    title = "Duplicate Document in Exam"


class FileTooLargeError(ScholiaError):
    """Raised when an uploaded file exceeds ``UPLOAD_MAX_FILE_SIZE_MB``."""

    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    error_code = "file_too_large"
    title = "File Too Large"


class UnsupportedMediaTypeError(ScholiaError):
    """Raised when an uploaded file MIME type or signature is not permitted."""

    status_code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
    error_code = "unsupported_media_type"
    title = "Unsupported Media Type"


class InsufficientBibliographyError(ScholiaError):
    """Raised when selected syllabus topics lack active indexed bibliography chunks."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    error_code = "insufficient_bibliography"
    title = "Insufficient Bibliography Coverage"


class BudgetExceededError(ScholiaError):
    """Raised when daily or per-job USD LLM spend caps have been reached."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    error_code = "budget_exceeded"
    title = "LLM Budget Cap Exceeded"


class EmbeddingConfigMismatchError(ScholiaError):
    """Raised when active ``.env`` embedding settings diverge from ``system_embedding_config``."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    error_code = "embedding_config_mismatch"
    title = "Embedding Configuration Mismatch"


def build_problem_response(
    *,
    request: Request,
    status_code: int,
    error_code: str,
    title: str,
    detail: str,
    meta: dict[str, Any] | None = None,
) -> JSONResponse:
    """Construct a serialized RFC 9457 ``application/problem+json`` response.

    Args:
        request (Request): Incoming FastAPI request providing the instance path.
        status_code (int): HTTP status code to emit.
        error_code (str): Canonical snake_case error code.
        title (str): Short problem summary.
        detail (str): Human-readable explanation of the error.
        meta (dict[str, Any] | None, optional): Optional structured metadata payload.

    Returns:
        JSONResponse: Response with ``Content-Type: application/problem+json``.
    """
    slug = error_code.replace("_", "-")
    payload = ProblemDetail(
        type=f"{PROBLEM_TYPE_BASE}/{slug}",
        title=title,
        status=status_code,
        detail=detail,
        error_code=error_code,
        instance=request.url.path,
        request_id=request_id_var.get(),
        meta=meta or {},
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(mode="json"),
        media_type=PROBLEM_MEDIA_TYPE,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach canonical RFC 9457 exception handlers to a FastAPI application instance.

    Args:
        app (FastAPI): Target FastAPI application to register handlers on.
    """

    @app.exception_handler(ScholiaError)
    async def handle_scholia_error(request: Request, exc: ScholiaError) -> JSONResponse:
        """Translate ``ScholiaError`` subclasses into RFC 9457 responses."""
        return build_problem_response(
            request=request,
            status_code=exc.status_code,
            error_code=exc.error_code,
            title=exc.title,
            detail=exc.detail,
            meta=exc.meta,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        """Translate FastAPI/Pydantic validation errors into RFC 9457 responses."""
        return build_problem_response(
            request=request,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="validation_error",
            title="Validation Error",
            detail="Request payload or parameters failed validation.",
            meta={"errors": exc.errors()},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        """Translate framework HTTP exceptions (such as 404/405) into RFC 9457 responses."""
        error_code = (
            "resource_not_found"
            if exc.status_code == status.HTTP_404_NOT_FOUND
            else f"http_{exc.status_code}"
        )
        return build_problem_response(
            request=request,
            status_code=exc.status_code,
            error_code=error_code,
            title="HTTP Error",
            detail=str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        """Log unexpected errors without leaking internal details in responses."""
        logger.exception("Unhandled server exception: {}", exc)
        return build_problem_response(
            request=request,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="internal_server_error",
            title="Internal Server Error",
            detail="An unexpected internal error occurred.",
        )
