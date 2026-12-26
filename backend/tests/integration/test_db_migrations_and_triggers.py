from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from scholia.db.models import (
    Document,
    DocumentChunk,
    Exam,
    QuestionCitation,
    Simulation,
    SimulationQuestion,
    StoredFile,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic(args: list[str], database_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"alembic {args} failed:\n{result.stdout}\n{result.stderr}"


@pytest.mark.integration
async def test_alembic_upgrade_downgrade_roundtrip_and_trigger_existence(
    pg_engine: AsyncEngine,
) -> None:
    url = str(pg_engine.url.render_as_string(hide_password=False))
    _run_alembic(["downgrade", "base"], url)
    _run_alembic(["upgrade", "head"], url)

    async with pg_engine.connect() as conn:
        tables_res = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        tables = {row[0] for row in tables_res.fetchall()}
        assert "exams" in tables
        assert "question_citations" in tables
        assert "jobs" in tables

        trigger_res = await conn.execute(
            text(
                "SELECT tgname FROM pg_trigger "
                "WHERE tgname = 'trg_validate_question_citation_grounding'"
            )
        )
        assert trigger_res.scalar_one_or_none() == "trg_validate_question_citation_grounding"


@pytest.mark.integration
async def test_question_citations_grounding_trigger_and_snapshot_preservation(
    db_session: AsyncSession,
) -> None:
    owner_id = uuid4()
    exam_a = Exam(owner_id=owner_id, name="Exam A")
    exam_b = Exam(owner_id=owner_id, name="Exam B")
    db_session.add_all([exam_a, exam_b])
    await db_session.flush()

    sha_a = hashlib.sha256(f"book-a-{uuid4()}".encode()).hexdigest()
    sha_b = hashlib.sha256(f"book-b-{uuid4()}".encode()).hexdigest()
    blob_a = StoredFile(
        sha256=sha_a,
        storage_key=f"blobs/{sha_a[:2]}/{sha_a}",
        mime_type="application/pdf",
        size_bytes=1024,
    )
    blob_b = StoredFile(
        sha256=sha_b,
        storage_key=f"blobs/{sha_b[:2]}/{sha_b}",
        mime_type="application/pdf",
        size_bytes=2048,
    )
    db_session.add_all([blob_a, blob_b])
    await db_session.flush()

    doc_a = Document(
        owner_id=owner_id,
        exam_id=exam_a.id,
        stored_file_id=blob_a.id,
        doc_type="bibliography",
        sha256=sha_a,
        original_filename="book_a.pdf",
        work_title="Book A",
    )
    doc_b = Document(
        owner_id=owner_id,
        exam_id=exam_b.id,
        stored_file_id=blob_b.id,
        doc_type="bibliography",
        sha256=sha_b,
        original_filename="book_b.pdf",
        work_title="Book B",
    )
    db_session.add_all([doc_a, doc_b])
    await db_session.flush()

    chunk_a = DocumentChunk(
        exam_id=exam_a.id,
        document_id=doc_a.id,
        chunk_index=0,
        content="Art. 37 da Constituicao Federal estabelece os principios LIMPE.",
        content_hash=hashlib.sha256(b"chunk-a").hexdigest(),
        token_count=20,
        work_title="Book A",
        page_start=12,
        page_end=12,
    )
    chunk_b = DocumentChunk(
        exam_id=exam_b.id,
        document_id=doc_b.id,
        chunk_index=0,
        content="Unrelated content from Exam B.",
        content_hash=hashlib.sha256(b"chunk-b").hexdigest(),
        token_count=12,
        work_title="Book B",
        page_start=5,
        page_end=5,
    )
    db_session.add_all([chunk_a, chunk_b])
    await db_session.flush()

    sim_a = Simulation(
        owner_id=owner_id,
        exam_id=exam_a.id,
        title="Simulado A",
        question_format="multiple_choice",
        requested_question_count=1,
    )
    db_session.add(sim_a)
    await db_session.flush()

    question_a = SimulationQuestion(
        simulation_id=sim_a.id,
        topic_title_snapshot="Principios da Administracao",
        order_index=0,
        question_type="multiple_choice",
        difficulty="medium",
        stem="Quais sao os principios expressos no art. 37?",
        options_json=[{"label": "A", "text": "LIMPE", "explanation": "Correta"}],
        correct_answer="A",
        general_scholium="Fundamentado no Art. 37.",
    )
    db_session.add(question_a)
    await db_session.commit()

    # Capture UUIDs before rollbacks expire ORM instances in the async session.
    exam_a_id = exam_a.id
    exam_b_id = exam_b.id
    blob_a_id = blob_a.id
    blob_b_id = blob_b.id
    chunk_a_id = chunk_a.id
    chunk_b_id = chunk_b.id
    question_a_id = question_a.id

    # 1. Trigger must reject NULL chunk_id on INSERT
    with pytest.raises(IntegrityError):
        db_session.add(
            QuestionCitation(
                simulation_question_id=question_a_id,
                chunk_id=None,
                quoted_excerpt="Fabricated quote without chunk",
                work_title_snapshot="Fake",
            )
        )
        await db_session.commit()
    await db_session.rollback()

    # 2. Trigger must reject chunk_id belonging to Exam B
    with pytest.raises(IntegrityError):
        db_session.add(
            QuestionCitation(
                simulation_question_id=question_a_id,
                chunk_id=chunk_b_id,
                quoted_excerpt="Cross-exam quote",
                work_title_snapshot="Book B",
            )
        )
        await db_session.commit()
    await db_session.rollback()

    # 3. Trigger accepts valid same-exam chunk_id
    valid_citation = QuestionCitation(
        simulation_question_id=question_a_id,
        chunk_id=chunk_a_id,
        option_label="A",
        quoted_excerpt="Art. 37 da Constituicao Federal estabelece os principios LIMPE.",
        work_title_snapshot="Book A",
        page_start_snapshot=12,
        page_end_snapshot=12,
    )
    db_session.add(valid_citation)
    await db_session.commit()
    citation_id = valid_citation.id

    # 4. Deleting the source chunk sets chunk_id=NULL while preserving historical snapshot
    await db_session.execute(
        text("DELETE FROM document_chunks WHERE id = :cid"),
        {"cid": chunk_a_id},
    )
    await db_session.commit()
    db_session.expire_all()

    refreshed = await db_session.scalar(
        select(QuestionCitation).where(QuestionCitation.id == citation_id)
    )
    assert refreshed is not None
    assert refreshed.chunk_id is None
    assert refreshed.work_title_snapshot == "Book A"
    assert refreshed.quoted_excerpt.startswith("Art. 37")

    # Cleanup
    await db_session.execute(
        text("DELETE FROM exams WHERE id IN (:a, :b)"),
        {"a": exam_a_id, "b": exam_b_id},
    )
    await db_session.execute(
        text("DELETE FROM stored_files WHERE id IN (:a, :b)"),
        {"a": blob_a_id, "b": blob_b_id},
    )
    await db_session.commit()
