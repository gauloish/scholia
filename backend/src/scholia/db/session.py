"""Async SQLAlchemy 2.0 engine factory, session dependency, and health probe."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Request
from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from scholia.core.config import Settings


def create_async_engine_from_settings(settings: Settings) -> AsyncEngine:
    """Build a configured SQLAlchemy async engine backed by ``psycopg`` v3.

    Args:
        settings (Settings): Application settings supplying database URL and pool sizing.

    Returns:
        AsyncEngine: Configured async engine with pre-ping connection validation enabled.
    """
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session maker bound to ``engine`` with ``expire_on_commit=False``.

    Args:
        engine (AsyncEngine): Active SQLAlchemy async engine.

    Returns:
        async_sessionmaker[AsyncSession]: Factory producing scoped ``AsyncSession`` instances.
    """
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        autoflush=False,
        expire_on_commit=False,
    )


async def check_database_health(engine: AsyncEngine) -> bool:
    """Verify PostgreSQL connectivity using a lightweight ``SELECT 1`` probe.

    Args:
        engine (AsyncEngine): Async engine connected to the target PostgreSQL instance.

    Returns:
        bool: ``True`` when the probe succeeds, ``False`` if an exception occurs.
    """
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return True
    except Exception as exc:
        logger.warning("Database health check failed: {}", exc)
        return False


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a request-scoped ``AsyncSession`` from FastAPI application state.

    Args:
        request (Request): Incoming FastAPI request holding ``app.state.session_factory``.

    Yields:
        AsyncSession: Active asynchronous database session closed automatically after request.

    Raises:
        RuntimeError: If ``session_factory`` has not been initialized on ``app.state``.
    """
    session_factory: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state,
        "session_factory",
        None,
    )
    if session_factory is None:
        raise RuntimeError("Database session_factory is not initialized on FastAPI app state.")

    async with session_factory() as session:
        yield session
