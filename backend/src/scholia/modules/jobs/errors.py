"""Job execution exception types and non-retryable error classification.

Implements the retry vs. terminal failure policy defined in
``docs/specs/03-data-storage-and-async.md`` (Section 5.2).
"""

from __future__ import annotations

NON_RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "budget_exceeded",
        "insufficient_bibliography",
        "corrupted_pdf",
        "vlm_limit_exceeded",
        "invalid_page_range",
        "unregistered_job_handler",
        "generation_quality_threshold_failed",
    }
)


def is_retryable_error_code(error_code: str) -> bool:
    """Return whether a canonical error code is eligible for automatic backoff retries.

    Args:
        error_code (str): Machine-readable snake_case error code reported by a job handler.

    Returns:
        bool: ``True`` if the failure is considered transient and retryable, ``False`` otherwise.
    """
    return error_code not in NON_RETRYABLE_ERROR_CODES


class JobCancelledError(Exception):
    """Raised cooperatively inside a job handler when cancellation has been requested."""


class JobExecutionError(Exception):
    """Structured exception raised by job handlers to report domain or transient failures.

    Attributes:
        error_code (str): Machine-readable snake_case error identifier persisted on the job row.
        detail (str): Human-readable failure explanation persisted in ``jobs.error_message``.
        retryable (bool): Whether the worker may schedule a backoff retry if attempts remain.
    """

    def __init__(
        self,
        error_code: str,
        detail: str,
        *,
        retryable: bool | None = None,
    ) -> None:
        """Initialize a structured job execution error.

        Args:
            error_code (str): Machine-readable snake_case error identifier.
            detail (str): Human-readable explanation of the failure cause.
            retryable (bool | None, optional): Explicit retry override. When ``None``, derived
                from ``is_retryable_error_code(error_code)``. Defaults to ``None``.
        """
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail
        self.retryable = is_retryable_error_code(error_code) if retryable is None else retryable
