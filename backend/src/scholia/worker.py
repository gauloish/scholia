"""Async background worker entrypoint for the Docker Compose ``worker`` service.

Drives the PostgreSQL ``SKIP LOCKED`` job runner, heartbeat leases, stale-lock recovery,
and ``LISTEN/NOTIFY`` progress emissions defined in ``docs/specs/03-data-storage-and-async.md``.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Mapping

from loguru import logger

from scholia.ai.llm.traces import AgentTraceRepository
from scholia.core.config import Settings, get_settings
from scholia.core.logging import configure_logging
from scholia.db.base import JobType
from scholia.db.session import create_async_engine_from_settings, create_session_factory
from scholia.modules.jobs.runner import JobHandler, JobWorker


def build_default_handlers() -> dict[JobType, JobHandler]:
    """Build the default worker handler registry for active domain pipelines.

    Returns:
        dict[JobType, JobHandler]: Mapping from ``JobType`` to async execution handler.
            Domain pipeline handlers are registered progressively in PR-08, PR-10, and PR-12.
    """
    return {}


async def run_worker(
    settings: Settings | None = None,
    *,
    enable_db: bool | None = None,
    handlers: Mapping[JobType, JobHandler] | None = None,
) -> None:
    """Initialize worker dependencies and run the ``SKIP LOCKED`` loop until shutdown signal.

    Args:
        settings (Settings | None, optional): Configuration override for tests.
            Defaults to ``None`` (loads via ``get_settings()``).
        enable_db (bool | None, optional): Whether to connect to PostgreSQL and poll ``jobs``.
            Defaults to ``True`` when ``app_env != "test"``.
        handlers (Mapping[JobType, JobHandler] | None, optional): Explicit handler registry
            override for integration tests. Defaults to ``build_default_handlers()``.
    """
    resolved_settings = settings if settings is not None else get_settings()
    should_enable_db = resolved_settings.app_env != "test" if enable_db is None else enable_db

    configure_logging(
        log_level=resolved_settings.log_level,
        log_format=resolved_settings.log_format,
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    logger.info(
        "Scholia worker starting (max_jobs={}, max_ingestion_jobs={}, db_enabled={}).",
        resolved_settings.worker_max_concurrent_jobs,
        resolved_settings.worker_max_concurrent_ingestion_jobs,
        should_enable_db,
    )

    if not should_enable_db:
        await stop_event.wait()
        logger.info("Scholia worker shutting down gracefully.")
        return

    engine = create_async_engine_from_settings(resolved_settings)
    session_factory = create_session_factory(engine)
    worker = JobWorker(
        settings=resolved_settings,
        session_factory=session_factory,
        handlers=handlers if handlers is not None else build_default_handlers(),
        trace_repository=AgentTraceRepository(),
    )
    try:
        await worker.run(stop_event)
    finally:
        await engine.dispose()
        logger.info("Scholia worker shutting down gracefully.")


def main() -> None:
    """Run the async worker entrypoint from the CLI."""
    asyncio.run(run_worker())


if __name__ == "__main__":  # pragma: no cover
    main()
