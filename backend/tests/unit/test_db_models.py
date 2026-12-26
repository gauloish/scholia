from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

import scholia.db.models  # noqa: F401 - register all ORM models on Base.metadata
from scholia.core.config import Settings
from scholia.db.base import NAMING_CONVENTION, Base
from scholia.db.session import (
    check_database_health,
    create_async_engine_from_settings,
    create_session_factory,
    get_db_session,
)

EXPECTED_TABLES = {
    "exams",
    "syllabus_topics",
    "stored_files",
    "documents",
    "document_chunks",
    "chunk_topics",
    "past_questions",
    "past_question_topics",
    "simulations",
    "simulation_questions",
    "question_citations",
    "simulation_answers",
    "jobs",
    "llm_usage_logs",
    "llm_response_cache",
    "agent_execution_traces",
    "system_embedding_config",
}


def test_all_17_canonical_tables_are_registered_in_metadata() -> None:
    assert set(Base.metadata.tables.keys()) == EXPECTED_TABLES
    assert Base.metadata.naming_convention == NAMING_CONVENTION


def test_documents_unique_constraint_and_jobs_partial_index_compile_to_postgres_ddl() -> None:
    pg_dialect = postgresql.dialect()

    documents_ddl = str(CreateTable(Base.metadata.tables["documents"]).compile(dialect=pg_dialect))
    assert "uq_documents_exam_sha256" in documents_ddl
    assert "UNIQUE (exam_id, sha256)" in documents_ddl

    jobs_table = Base.metadata.tables["jobs"]
    claimable_idx = next(idx for idx in jobs_table.indexes if idx.name == "ix_jobs_claimable")
    idx_ddl = str(CreateIndex(claimable_idx).compile(dialect=pg_dialect))
    assert "WHERE status = 'pending'" in idx_ddl
    assert "priority DESC" in idx_ddl

    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=pg_dialect))
        assert f"CREATE TABLE {table.name}" in ddl


def test_create_engine_and_session_factory_from_settings() -> None:
    settings = Settings(app_env="test")
    engine = create_async_engine_from_settings(settings)
    factory = create_session_factory(engine)
    assert factory is not None


async def test_check_database_health_returns_true_on_success_and_false_on_error() -> None:
    mock_conn = AsyncMock()
    mock_ctx = AsyncMock()
    mock_ctx.__aenter__.return_value = mock_conn
    mock_ctx.__aexit__.return_value = None

    ok_engine = MagicMock()
    ok_engine.connect.return_value = mock_ctx
    assert await check_database_health(ok_engine) is True
    mock_conn.execute.assert_awaited_once()

    bad_ctx = AsyncMock()
    bad_ctx.__aenter__.side_effect = ConnectionError("pg unavailable")
    bad_engine = MagicMock()
    bad_engine.connect.return_value = bad_ctx
    assert await check_database_health(bad_engine) is False


async def test_get_db_session_yields_session_and_raises_when_uninitialized() -> None:
    unconfigured_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    with pytest.raises(RuntimeError, match="session_factory"):
        async for _ in get_db_session(unconfigured_request):  # type: ignore[arg-type]
            pass

    mock_session = AsyncMock()
    session_ctx = AsyncMock()
    session_ctx.__aenter__.return_value = mock_session
    session_ctx.__aexit__.return_value = None
    session_factory = MagicMock(return_value=session_ctx)

    configured_request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(session_factory=session_factory))
    )
    yielded = [
        session
        async for session in get_db_session(configured_request)  # type: ignore[arg-type]
    ]
    assert yielded == [mock_session]
