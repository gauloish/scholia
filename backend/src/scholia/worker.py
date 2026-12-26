"""Async background worker entrypoint placeholder for the Docker Compose ``worker`` service.

The PostgreSQL ``SKIP LOCKED`` job consumption loop, heartbeats, and ``LISTEN/NOTIFY``
dispatching are implemented in PR-04 (``docs/specs/03-data-storage-and-async.md``).
"""

from __future__ import annotations

import asyncio
import signal

from loguru import logger

from scholia.core.config import Settings, get_settings
from scholia.core.logging import configure_logging


async def run_worker(settings: Settings | None = None) -> None:
    """Initialize worker configuration and wait cleanly until shutdown signal.

    Args:
        settings (Settings | None, optional): Configuration override for tests.
            Defaults to ``None`` (loads via ``get_settings()``).
    """
    resolved_settings = settings if settings is not None else get_settings()
    configure_logging(
        log_level=resolved_settings.log_level,
        log_format=resolved_settings.log_format,
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    logger.info(
        "Scholia worker bootstrap ready (max_jobs={}, max_ingestion_jobs={}).",
        resolved_settings.worker_max_concurrent_jobs,
        resolved_settings.worker_max_concurrent_ingestion_jobs,
    )
    await stop_event.wait()
    logger.info("Scholia worker shutting down gracefully.")


def main() -> None:
    """Run the async worker entrypoint from the CLI."""
    asyncio.run(run_worker())


if __name__ == "__main__":  # pragma: no cover
    main()
