"""Structured Loguru logging with stdlib interception, correlation context, and secret redaction.

Implements the observability and privacy specifications in
``docs/specs/06-agentic-architecture-and-llm-ops.md`` (Section 5.1) and ``RNF-07``.
"""

from __future__ import annotations

import logging
import re
import sys
from contextvars import ContextVar
from types import FrameType
from typing import Any, Literal, TextIO

from loguru import logger

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
job_id_var: ContextVar[str | None] = ContextVar("job_id", default=None)
exam_id_var: ContextVar[str | None] = ContextVar("exam_id", default=None)
owner_id_var: ContextVar[str | None] = ContextVar("owner_id", default=None)
agent_role_var: ContextVar[str | None] = ContextVar("agent_role", default=None)

REDACTED_PLACEHOLDER = "***REDACTED***"

SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(://[^:\s/@]+:)([^@\s/]+)(@)"),
)

INTERCEPTED_LOGGERS: tuple[str, ...] = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "fastapi",
    "sqlalchemy.engine",
    "litellm",
    "agno",
)


def redact_secrets(text: str) -> str:
    """Mask API keys, bearer tokens, and URL credentials inside log text.

    Args:
        text (str): Raw log message or formatted exception string.

    Returns:
        str: Sanitized text with sensitive credential substrings replaced by ``***REDACTED***``.
    """
    sanitized = text
    sanitized = SECRET_PATTERNS[0].sub(REDACTED_PLACEHOLDER, sanitized)
    sanitized = SECRET_PATTERNS[1].sub(REDACTED_PLACEHOLDER, sanitized)
    sanitized = SECRET_PATTERNS[2].sub(REDACTED_PLACEHOLDER, sanitized)
    sanitized = SECRET_PATTERNS[3].sub(rf"\1{REDACTED_PLACEHOLDER}", sanitized)
    sanitized = SECRET_PATTERNS[4].sub(rf"\1{REDACTED_PLACEHOLDER}\3", sanitized)
    return sanitized


def _redact_value(value: Any) -> Any:
    """Recursively mask sensitive strings inside structured log extras.

    Args:
        value (Any): Extra field value attached to a Loguru record.

    Returns:
        Any: Sanitized copy of the value preserving container structure.
    """
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    return value


def bind_log_context(
    *,
    request_id: str | None = None,
    job_id: str | None = None,
    exam_id: str | None = None,
    owner_id: str | None = None,
    agent_role: str | None = None,
) -> None:
    """Bind correlation identifiers into task-local ``contextvars`` for structured logs.

    Args:
        request_id (str | None, optional): HTTP correlation ID. Defaults to ``None``.
        job_id (str | None, optional): Active async job UUID. Defaults to ``None``.
        exam_id (str | None, optional): Scoped exam UUID. Defaults to ``None``.
        owner_id (str | None, optional): Owner UUID. Defaults to ``None``.
        agent_role (str | None, optional): Active agent role name. Defaults to ``None``.
    """
    if request_id is not None:
        request_id_var.set(request_id)
    if job_id is not None:
        job_id_var.set(job_id)
    if exam_id is not None:
        exam_id_var.set(exam_id)
    if owner_id is not None:
        owner_id_var.set(owner_id)
    if agent_role is not None:
        agent_role_var.set(agent_role)


def clear_log_context() -> None:
    """Reset all task-local correlation identifiers to ``None``."""
    request_id_var.set(None)
    job_id_var.set(None)
    exam_id_var.set(None)
    owner_id_var.set(None)
    agent_role_var.set(None)


def _patch_record(record: Any) -> None:
    """Inject correlation context and redact secrets on every Loguru record before emission.

    Args:
        record (Any): Mutable Loguru record dictionary.
    """
    record["message"] = redact_secrets(str(record["message"]))
    extra = record["extra"]
    for key in list(extra.keys()):
        extra[key] = _redact_value(extra[key])

    extra.setdefault("request_id", request_id_var.get())
    extra.setdefault("job_id", job_id_var.get())
    extra.setdefault("exam_id", exam_id_var.get())
    extra.setdefault("owner_id", owner_id_var.get())
    extra.setdefault("agent_role", agent_role_var.get())


class InterceptHandler(logging.Handler):
    """Standard-library ``logging.Handler`` redirecting third-party logs into Loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        """Forward a standard ``LogRecord`` to Loguru preserving level and caller depth.

        Args:
            record (logging.LogRecord): Standard library log record to forward.
        """
        level: str | int
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame: FrameType | None = logging.currentframe()
        depth = 2
        while frame is not None and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def configure_logging(
    log_level: str = "INFO",
    log_format: Literal["pretty", "json"] = "pretty",
    *,
    sink: TextIO | None = None,
) -> int:
    """Configure Loguru sinks, secret redaction patcher, and stdlib logging interception.

    Args:
        log_level (str, optional): Minimum severity level (e.g., ``INFO``). Defaults to ``"INFO"``.
        log_format (Literal["pretty", "json"], optional): Output mode. Defaults to ``"pretty"``.
        sink (TextIO | None, optional): Target stream override (useful in tests).
            Defaults to ``None`` (uses ``sys.stdout``).

    Returns:
        int: Loguru handler ID created for the configured sink.
    """
    logger.remove()
    logger.configure(patcher=_patch_record)

    target_sink: TextIO = sink if sink is not None else sys.stdout
    serialize = log_format == "json"
    fmt = (
        "{message}"
        if serialize
        else (
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> | "
            "req={extra[request_id]} job={extra[job_id]} | "
            "<level>{message}</level>"
        )
    )
    handler_id = logger.add(
        target_sink,
        level=log_level,
        format=fmt,
        serialize=serialize,
        backtrace=False,
        diagnose=False,
    )

    intercept_handler = InterceptHandler()
    logging.basicConfig(handlers=[intercept_handler], level=0, force=True)
    for logger_name in INTERCEPTED_LOGGERS:
        stdlib_logger = logging.getLogger(logger_name)
        stdlib_logger.handlers = [intercept_handler]
        stdlib_logger.propagate = False
        stdlib_logger.disabled = False

    return handler_id
