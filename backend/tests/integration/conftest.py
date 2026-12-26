from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from scholia.db.session import create_session_factory


def _integration_database_url() -> str:
    return os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg://scholia:test-password@localhost:5432/scholia_test",
    )


@pytest.fixture
async def pg_engine() -> AsyncIterator[AsyncEngine]:
    url = _integration_database_url()
    engine = create_async_engine(url, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await engine.dispose()
        if os.environ.get("CI", "").lower() == "true":
            pytest.fail(f"PostgreSQL integration database must be reachable in CI ({url}): {exc}")
        pytest.skip(f"PostgreSQL not reachable locally ({exc}); skipping integration test.")

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(pg_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = create_session_factory(pg_engine)
    async with factory() as session:
        yield session
