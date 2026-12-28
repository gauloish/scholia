"""Async background worker entrypoint for the Docker Compose ``worker`` service.

Drives the PostgreSQL ``SKIP LOCKED`` job runner, heartbeat leases, stale-lock recovery,
embedding compatibility guard, and ``LISTEN/NOTIFY`` progress emissions defined in
``docs/specs/03-data-storage-and-async.md`` and ``docs/specs/05-ingestion-and-rag.md``.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Mapping

from loguru import logger

from scholia.ai.embeddings.guard import EmbeddingConfigGuard
from scholia.ai.embeddings.litellm_embeddings import LiteLLMEmbeddingService
from scholia.ai.embeddings.protocol import EmbeddingService
from scholia.ai.embeddings.reindex import build_reindex_embeddings_handler
from scholia.ai.llm.traces import AgentTraceRepository
from scholia.ai.retrieval.protocol import VectorStore
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.core.config import Settings, get_settings
from scholia.core.logging import configure_logging
from scholia.db.base import JobType
from scholia.db.session import create_async_engine_from_settings, create_session_factory
from scholia.modules.jobs.runner import JobHandler, JobWorker


def build_default_handlers(
    *,
    vector_store: VectorStore | None = None,
    embedding_service: EmbeddingService | None = None,
) -> dict[JobType, JobHandler]:
    """Build the default worker handler registry for active domain pipelines.

    Args:
        vector_store (VectorStore | None, optional): Vector store boundary required by
            ``reindex_embeddings`` and ingestion handlers.
        embedding_service (EmbeddingService | None, optional): Dense embedding service
            required by ``reindex_embeddings`` and ingestion handlers.

    Returns:
        dict[JobType, JobHandler]: Mapping from ``JobType`` to async execution handler.
            Additional ingestion and simulation handlers are registered in PR-10 and PR-12.
    """
    handlers: dict[JobType, JobHandler] = {}
    if vector_store is not None and embedding_service is not None:
        handlers[JobType.REINDEX_EMBEDDINGS] = build_reindex_embeddings_handler(
            vector_store=vector_store,
            embedding_service=embedding_service,
        )
    return handlers


async def run_worker(
    settings: Settings | None = None,
    *,
    enable_db: bool | None = None,
    handlers: Mapping[JobType, JobHandler] | None = None,
    vector_store: VectorStore | None = None,
    embedding_service: EmbeddingService | None = None,
) -> None:
    """Initialize worker dependencies and run the ``SKIP LOCKED`` loop until shutdown signal.

    Args:
        settings (Settings | None, optional): Configuration override for tests.
            Defaults to ``None`` (loads via ``get_settings()``).
        enable_db (bool | None, optional): Whether to connect to PostgreSQL and poll ``jobs``.
            Defaults to ``True`` when ``app_env != "test"``.
        handlers (Mapping[JobType, JobHandler] | None, optional): Explicit handler registry
            override for integration tests. Defaults to ``build_default_handlers(...)``.
        vector_store (VectorStore | None, optional): Optional ``VectorStore`` boundary override.
        embedding_service (EmbeddingService | None, optional): Optional ``EmbeddingService``
            boundary override.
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
    created_qdrant_store: QdrantVectorStore | None = None
    active_vector_store: VectorStore | None = vector_store
    active_embedding_service: EmbeddingService | None = embedding_service

    if handlers is None:
        if active_vector_store is None:
            created_qdrant_store = QdrantVectorStore.from_settings(resolved_settings)
            active_vector_store = created_qdrant_store
        if active_embedding_service is None:
            active_embedding_service = LiteLLMEmbeddingService(
                settings=resolved_settings,
                session_factory=session_factory,
            )

    embedding_guard = EmbeddingConfigGuard()
    try:
        async with session_factory() as session:
            cfg_status = await embedding_guard.initialize_or_check(session, resolved_settings)
            await session.commit()
        if not cfg_status.aligned:
            logger.critical(
                "Worker detected embedding configuration mismatch; awaiting reindex_embeddings: {}",
                cfg_status.mismatch_meta(),
            )
        elif active_vector_store is not None:
            try:
                await active_vector_store.ensure_collection(resolved_settings.embedding_dimensions)
            except Exception as exc:
                logger.warning(
                    "Worker could not verify Qdrant collection '{}' on startup: {}",
                    resolved_settings.qdrant_collection_name,
                    exc,
                )
    except Exception as exc:
        logger.warning("Worker skipped startup embedding_config check due to DB error: {}", exc)

    resolved_handlers = (
        handlers
        if handlers is not None
        else build_default_handlers(
            vector_store=active_vector_store,
            embedding_service=active_embedding_service,
        )
    )
    worker = JobWorker(
        settings=resolved_settings,
        session_factory=session_factory,
        handlers=resolved_handlers,
        trace_repository=AgentTraceRepository(),
    )
    try:
        await worker.run(stop_event)
    finally:
        if created_qdrant_store is not None:
            created_qdrant_store.close()
        await engine.dispose()
        logger.info("Scholia worker shutting down gracefully.")


def main() -> None:
    """Run the async worker entrypoint from the CLI."""
    asyncio.run(run_worker())


if __name__ == "__main__":  # pragma: no cover
    main()
