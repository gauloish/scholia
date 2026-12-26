from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient

from scholia.core.config import Settings
from scholia.main import create_app

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _make_alembic_config() -> Config:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return cfg


def test_alembic_has_single_head_and_emits_valid_offline_upgrade_and_downgrade_sql(
    capsys: pytest.CaptureFixture[str],
) -> None:
    upgrade_cfg = _make_alembic_config()
    script_dir = ScriptDirectory.from_config(upgrade_cfg)
    assert script_dir.get_heads() == ["0001_baseline_schema"]

    command.upgrade(upgrade_cfg, "head", sql=True)
    upgrade_sql = capsys.readouterr().out

    for table_name in (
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
    ):
        assert f"CREATE TABLE {table_name}" in upgrade_sql

    assert "uq_documents_exam_sha256" in upgrade_sql
    assert "CREATE INDEX ix_jobs_claimable ON jobs" in upgrade_sql
    assert "WHERE status = 'pending'" in upgrade_sql
    assert "CREATE OR REPLACE FUNCTION validate_question_citation_grounding()" in upgrade_sql
    assert "CREATE TRIGGER trg_validate_question_citation_grounding" in upgrade_sql
    assert "ck_simulations_ck_" not in upgrade_sql
    assert "fk_question_citations_sim_question" in upgrade_sql
    assert "fk_simulation_answers_sim_question" in upgrade_sql

    downgrade_cfg = _make_alembic_config()
    command.downgrade(downgrade_cfg, "0001_baseline_schema:base", sql=True)
    downgrade_sql = capsys.readouterr().out

    assert "DROP TRIGGER IF EXISTS trg_validate_question_citation_grounding" in downgrade_sql
    assert "DROP FUNCTION IF EXISTS validate_question_citation_grounding()" in downgrade_sql
    assert "DROP TABLE exams;" in downgrade_sql


async def test_health_endpoint_reports_ok_and_degraded_for_configured_db_engine() -> None:
    app = create_app(Settings(app_env="test"), enable_db=False)

    ok_conn = AsyncMock()
    ok_ctx = AsyncMock()
    ok_ctx.__aenter__.return_value = ok_conn
    ok_ctx.__aexit__.return_value = None
    ok_engine = MagicMock()
    ok_engine.connect.return_value = ok_ctx
    app.state.db_engine = ok_engine

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ok_resp = await client.get("/api/v1/health")
    assert ok_resp.status_code == 200
    assert ok_resp.json()["status"] == "ok"
    assert ok_resp.json()["checks"]["database"] == "ok"

    bad_ctx = AsyncMock()
    bad_ctx.__aenter__.side_effect = ConnectionError("pg down")
    bad_engine = MagicMock()
    bad_engine.connect.return_value = bad_ctx
    app.state.db_engine = bad_engine

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        bad_resp = await client.get("/api/v1/health")
    assert bad_resp.status_code == 200
    assert bad_resp.json()["status"] == "degraded"
    assert bad_resp.json()["checks"]["database"] == "error"
