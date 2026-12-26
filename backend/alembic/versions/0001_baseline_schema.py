"""Create initial Scholia MVP baseline PostgreSQL schema and citation grounding trigger.

Creates all 15 domain/operational tables plus ``chunk_topics`` and ``past_question_topics``
defined in ``docs/specs/03-data-storage-and-async.md``, including:
- Level-1 physical deduplication (``stored_files``) and level-2 logical deduplication
  (``uq_documents_exam_sha256``).
- Partial index ``ix_jobs_claimable`` for PostgreSQL ``SKIP LOCKED`` worker claims.
- ``BEFORE INSERT`` trigger ``trg_validate_question_citation_grounding`` enforcing
  ``RNF-02`` (non-null ``chunk_id`` belonging to the same ``exam_id``) while allowing
  ``ON DELETE SET NULL`` snapshot preservation when source bibliography is deleted later.

Revision ID: 0001_baseline_schema
Revises:
Create Date: 2026-12-26 02:20:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_baseline_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CITATION_GROUNDING_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION validate_question_citation_grounding()
RETURNS TRIGGER AS $$
DECLARE
    chunk_exam_id UUID;
    question_exam_id UUID;
BEGIN
    IF NEW.chunk_id IS NULL THEN
        RAISE EXCEPTION 'question_citations.chunk_id cannot be NULL on INSERT (RNF-02)'
            USING ERRCODE = '23502';
    END IF;

    SELECT dc.exam_id INTO chunk_exam_id
    FROM document_chunks dc
    WHERE dc.id = NEW.chunk_id;

    SELECT s.exam_id INTO question_exam_id
    FROM simulation_questions sq
    JOIN simulations s ON s.id = sq.simulation_id
    WHERE sq.id = NEW.simulation_question_id;

    IF chunk_exam_id IS NULL OR question_exam_id IS NULL OR chunk_exam_id <> question_exam_id THEN
        RAISE EXCEPTION 'question_citations.chunk_id must belong to same exam_id (RNF-02)'
            USING ERRCODE = '23514';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""

CITATION_GROUNDING_TRIGGER_SQL = """
CREATE TRIGGER trg_validate_question_citation_grounding
BEFORE INSERT ON question_citations
FOR EACH ROW
EXECUTE FUNCTION validate_question_citation_grounding()
"""


def upgrade() -> None:
    # 1. exams
    op.create_table(
        "exams",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("institution", sa.String(length=150), nullable=True),
        sa.Column("board", sa.String(length=150), nullable=True),
        sa.Column("target_year", sa.SmallInteger(), nullable=True),
        sa.Column("language", sa.String(length=16), server_default="pt-BR", nullable=False),
        sa.Column(
            "default_question_format",
            sa.String(length=32),
            server_default="multiple_choice",
            nullable=False,
        ),
        sa.Column("options_count", sa.SmallInteger(), server_default="5", nullable=False),
        sa.Column(
            "wrong_answer_penalty",
            sa.Numeric(precision=4, scale=2),
            server_default="0.00",
            nullable=False,
        ),
        sa.Column("allow_blank", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "target_year IS NULL OR (target_year >= 1990 AND target_year <= 2100)",
            name=op.f("ck_exams_target_year_range"),
        ),
        sa.CheckConstraint(
            "default_question_format IN ('multiple_choice', 'true_false')",
            name=op.f("ck_exams_default_question_format_valid"),
        ),
        sa.CheckConstraint("options_count IN (4, 5)", name=op.f("ck_exams_options_count_valid")),
        sa.CheckConstraint(
            "wrong_answer_penalty >= 0.00 AND wrong_answer_penalty <= 2.00",
            name=op.f("ck_exams_wrong_answer_penalty_range"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_exams"),
    )
    op.create_index("ix_exams_owner_id", "exams", ["owner_id"])

    # 2. stored_files
    op.create_table(
        "stored_files",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("sha256", sa.CHAR(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("mime_type", sa.String(length=120), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_stored_files_size_bytes_positive")),
        sa.PrimaryKeyConstraint("id", name="pk_stored_files"),
        sa.UniqueConstraint("sha256", name="uq_stored_files_sha256"),
        sa.UniqueConstraint("storage_key", name="uq_stored_files_storage_key"),
    )

    # 3. system_embedding_config
    op.create_table(
        "system_embedding_config",
        sa.Column("id", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("embedding_model", sa.String(length=120), nullable=False),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=False),
        sa.Column("qdrant_collection_name", sa.String(length=120), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_system_embedding_config_singleton_id")),
        sa.CheckConstraint(
            "embedding_dimensions > 0",
            name=op.f("ck_system_embedding_config_dimensions_positive"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_system_embedding_config"),
    )

    # 4. llm_response_cache
    op.create_table(
        "llm_response_cache",
        sa.Column("cache_key", sa.CHAR(length=64), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("response_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_accessed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("cache_key", name="pk_llm_response_cache"),
    )

    # 5. documents
    op.create_table(
        "documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("stored_file_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("answer_key_file_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("answer_key_raw_text", sa.Text(), nullable=True),
        sa.Column("doc_type", sa.String(length=32), nullable=False),
        sa.Column("sha256", sa.CHAR(length=64), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("work_title", sa.String(length=300), nullable=True),
        sa.Column("author", sa.String(length=200), nullable=True),
        sa.Column("board", sa.String(length=150), nullable=True),
        sa.Column("exam_year", sa.SmallInteger(), nullable=True),
        sa.Column("page_range_start", sa.Integer(), nullable=True),
        sa.Column("page_range_end", sa.Integer(), nullable=True),
        sa.Column(
            "default_topic_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("total_pages", sa.Integer(), nullable=True),
        sa.Column("vlm_pages_used", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "doc_type IN ('syllabus', 'bibliography', 'past_exam')",
            name=op.f("ck_documents_doc_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'ready', 'failed')",
            name=op.f("ck_documents_status_valid"),
        ),
        sa.CheckConstraint(
            "page_range_start IS NULL OR page_range_start >= 1",
            name=op.f("ck_documents_page_range_start_min"),
        ),
        sa.CheckConstraint(
            "page_range_end IS NULL OR page_range_start IS NULL "
            "OR page_range_end >= page_range_start",
            name=op.f("ck_documents_page_range_bounds"),
        ),
        sa.ForeignKeyConstraint(
            ["answer_key_file_id"],
            ["stored_files.id"],
            name="fk_documents_answer_key_file_id_stored_files",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_documents_exam_id_exams",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["stored_file_id"],
            ["stored_files.id"],
            name="fk_documents_stored_file_id_stored_files",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint("exam_id", "sha256", name="uq_documents_exam_sha256"),
    )
    op.create_index("ix_documents_owner_id", "documents", ["owner_id"])
    op.create_index("ix_documents_exam_type", "documents", ["owner_id", "exam_id", "doc_type"])
    op.create_index("ix_documents_exam_status", "documents", ["exam_id", "status"])

    # 6. syllabus_topics
    op.create_table(
        "syllabus_topics",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("code", sa.String(length=40), nullable=True),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("order_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("depth", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("source_document_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "depth >= 0 AND depth <= 6", name=op.f("ck_syllabus_topics_depth_range")
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_syllabus_topics_exam_id_exams",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["syllabus_topics.id"],
            name="fk_syllabus_topics_parent_id_syllabus_topics",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_document_id"],
            ["documents.id"],
            name="fk_syllabus_topics_source_document_id_documents",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_syllabus_topics"),
    )
    op.create_index("ix_syllabus_topics_exam_id", "syllabus_topics", ["exam_id"])
    op.create_index("ix_syllabus_topics_parent_id", "syllabus_topics", ["parent_id"])
    op.create_index(
        "ix_syllabus_topics_tree",
        "syllabus_topics",
        ["exam_id", "parent_id", "order_index"],
    )

    # 7. document_chunks
    op.create_table(
        "document_chunks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("work_title", sa.String(length=300), nullable=False),
        sa.Column("author", sa.String(length=200), nullable=True),
        sa.Column("chapter", sa.String(length=300), nullable=True),
        sa.Column("section", sa.String(length=300), nullable=True),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "token_count > 0",
            name=op.f("ck_document_chunks_token_count_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_chunks_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_document_chunks_exam_id_exams",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_chunks"),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_doc_index"),
    )
    op.create_index("ix_document_chunks_exam_id", "document_chunks", ["exam_id"])
    op.create_index("ix_document_chunks_document_id", "document_chunks", ["document_id"])
    op.create_index(
        "ix_document_chunks_exam_active",
        "document_chunks",
        ["exam_id", "is_active"],
    )

    # 8. chunk_topics
    op.create_table(
        "chunk_topics",
        sa.Column("chunk_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("topic_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("similarity_score", sa.Float(), nullable=True),
        sa.CheckConstraint(
            "source IN ('manual', 'auto')", name=op.f("ck_chunk_topics_source_valid")
        ),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["document_chunks.id"],
            name="fk_chunk_topics_chunk_id_document_chunks",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["syllabus_topics.id"],
            name="fk_chunk_topics_topic_id_syllabus_topics",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("chunk_id", "topic_id", name="pk_chunk_topics"),
    )
    op.create_index("ix_chunk_topics_topic_id", "chunk_topics", ["topic_id"])

    # 9. past_questions
    op.create_table(
        "past_questions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("question_number", sa.String(length=32), nullable=True),
        sa.Column("question_type", sa.String(length=32), nullable=False),
        sa.Column("stem", sa.Text(), nullable=False),
        sa.Column(
            "options_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("correct_answer", sa.String(length=16), nullable=True),
        sa.Column("board", sa.String(length=150), nullable=True),
        sa.Column("exam_year", sa.SmallInteger(), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("has_visual_dependency", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "derived_image_keys",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "question_type IN ('multiple_choice', 'true_false')",
            name=op.f("ck_past_questions_question_type_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_past_questions_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_past_questions_exam_id_exams",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_past_questions"),
    )
    op.create_index("ix_past_questions_exam_id", "past_questions", ["exam_id"])
    op.create_index("ix_past_questions_document_id", "past_questions", ["document_id"])

    # 10. past_question_topics
    op.create_table(
        "past_question_topics",
        sa.Column("past_question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("topic_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.CheckConstraint(
            "source IN ('manual', 'auto')",
            name=op.f("ck_past_question_topics_source_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["past_question_id"],
            ["past_questions.id"],
            name="fk_past_question_topics_past_question_id_past_questions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["syllabus_topics.id"],
            name="fk_past_question_topics_topic_id_syllabus_topics",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("past_question_id", "topic_id", name="pk_past_question_topics"),
    )
    op.create_index("ix_past_question_topics_topic_id", "past_question_topics", ["topic_id"])

    # 11. jobs
    op.create_table(
        "jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_type", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("priority", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("progress_current", sa.Integer(), server_default="0", nullable=False),
        sa.Column("progress_total", sa.Integer(), server_default="0", nullable=False),
        sa.Column("stage_code", sa.String(length=64), nullable=True),
        sa.Column("stage_message", sa.String(length=300), nullable=True),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.SmallInteger(), server_default="3", nullable=False),
        sa.Column(
            "next_run_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_by", sa.String(length=120), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "job_type IN ('ingest_syllabus', 'ingest_bibliography', 'ingest_past_exam', "
            "'generate_simulation', 'reindex_embeddings')",
            name=op.f("ck_jobs_job_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'ready', 'failed', 'cancelled')",
            name=op.f("ck_jobs_status_valid"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_jobs_attempts_non_negative")),
        sa.CheckConstraint("max_attempts >= 1", name=op.f("ck_jobs_max_attempts_positive")),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_jobs_exam_id_exams",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
    )
    op.create_index("ix_jobs_owner_id", "jobs", ["owner_id"])
    op.create_index(
        "ix_jobs_claimable",
        "jobs",
        [sa.text("priority DESC"), sa.text("next_run_at ASC"), sa.text("created_at ASC")],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_jobs_owner_exam",
        "jobs",
        ["owner_id", "exam_id", sa.text("created_at DESC")],
    )

    # 12. simulations
    op.create_table(
        "simulations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("title", sa.String(length=250), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="generating", nullable=False),
        sa.Column("question_format", sa.String(length=32), nullable=False),
        sa.Column("options_count", sa.SmallInteger(), server_default="5", nullable=False),
        sa.Column(
            "wrong_answer_penalty",
            sa.Numeric(precision=4, scale=2),
            server_default="0.00",
            nullable=False,
        ),
        sa.Column("allow_blank", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("requested_question_count", sa.SmallInteger(), nullable=False),
        sa.Column("difficulty", sa.String(length=16), server_default="mixed", nullable=False),
        sa.Column("use_past_exam_style", sa.Boolean(), server_default="true", nullable=False),
        sa.Column(
            "selected_topic_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("time_limit_minutes", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("elapsed_seconds", sa.Integer(), nullable=True),
        sa.Column("correct_count", sa.SmallInteger(), nullable=True),
        sa.Column("wrong_count", sa.SmallInteger(), nullable=True),
        sa.Column("blank_count", sa.SmallInteger(), nullable=True),
        sa.Column("raw_score", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("net_score", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("percentage", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('generating', 'ready', 'in_progress', 'completed', 'failed')",
            name=op.f("ck_simulations_status_valid"),
        ),
        sa.CheckConstraint(
            "question_format IN ('multiple_choice', 'true_false')",
            name=op.f("ck_simulations_question_format_valid"),
        ),
        sa.CheckConstraint(
            "options_count IN (4, 5)",
            name=op.f("ck_simulations_options_count_valid"),
        ),
        sa.CheckConstraint(
            "wrong_answer_penalty >= 0.00 AND wrong_answer_penalty <= 2.00",
            name=op.f("ck_simulations_wrong_answer_penalty_range"),
        ),
        sa.CheckConstraint(
            "requested_question_count >= 1 AND requested_question_count <= 50",
            name=op.f("ck_simulations_requested_question_count_range"),
        ),
        sa.CheckConstraint(
            "difficulty IN ('easy', 'medium', 'hard', 'mixed')",
            name=op.f("ck_simulations_difficulty_valid"),
        ),
        sa.CheckConstraint(
            "time_limit_minutes IS NULL OR time_limit_minutes > 0",
            name=op.f("ck_simulations_time_limit_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_simulations_exam_id_exams",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_simulations_job_id_jobs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_simulations"),
    )
    op.create_index("ix_simulations_owner_id", "simulations", ["owner_id"])
    op.create_index("ix_simulations_exam_id", "simulations", ["exam_id"])

    # 13. simulation_questions
    op.create_table(
        "simulation_questions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("simulation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("topic_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("topic_title_snapshot", sa.String(length=300), nullable=False),
        sa.Column("order_index", sa.SmallInteger(), nullable=False),
        sa.Column("question_type", sa.String(length=32), nullable=False),
        sa.Column("difficulty", sa.String(length=16), nullable=False),
        sa.Column("stem", sa.Text(), nullable=False),
        sa.Column("options_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("correct_answer", sa.String(length=16), nullable=False),
        sa.Column("general_scholium", sa.Text(), nullable=False),
        sa.Column("refinement_rounds", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "question_type IN ('multiple_choice', 'true_false')",
            name=op.f("ck_simulation_questions_question_type_valid"),
        ),
        sa.CheckConstraint(
            "difficulty IN ('easy', 'medium', 'hard')",
            name=op.f("ck_simulation_questions_difficulty_valid"),
        ),
        sa.CheckConstraint(
            "refinement_rounds >= 0",
            name=op.f("ck_simulation_questions_refinement_rounds_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["simulation_id"],
            ["simulations.id"],
            name="fk_simulation_questions_simulation_id_simulations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["syllabus_topics.id"],
            name="fk_simulation_questions_topic_id_syllabus_topics",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_simulation_questions"),
        sa.UniqueConstraint(
            "simulation_id",
            "order_index",
            name="uq_simulation_questions_sim_order",
        ),
    )
    op.create_index("ix_simulation_questions_topic_id", "simulation_questions", ["topic_id"])

    # 14. question_citations
    op.create_table(
        "question_citations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("simulation_question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("option_label", sa.String(length=16), nullable=True),
        sa.Column("quoted_excerpt", sa.Text(), nullable=False),
        sa.Column("work_title_snapshot", sa.String(length=300), nullable=False),
        sa.Column("author_snapshot", sa.String(length=200), nullable=True),
        sa.Column("chapter_snapshot", sa.String(length=300), nullable=True),
        sa.Column("section_snapshot", sa.String(length=300), nullable=True),
        sa.Column("page_start_snapshot", sa.Integer(), nullable=True),
        sa.Column("page_end_snapshot", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["document_chunks.id"],
            name="fk_question_citations_chunk_id_document_chunks",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["simulation_question_id"],
            ["simulation_questions.id"],
            name=op.f("fk_question_citations_sim_question"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_question_citations"),
    )
    op.create_index(
        "ix_question_citations_simulation_question_id",
        "question_citations",
        ["simulation_question_id"],
    )
    op.create_index("ix_question_citations_chunk_id", "question_citations", ["chunk_id"])

    # 15. simulation_answers
    op.create_table(
        "simulation_answers",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("simulation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("simulation_question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("selected_answer", sa.String(length=16), nullable=True),
        sa.Column("flagged_for_review", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("is_correct", sa.Boolean(), nullable=True),
        sa.Column("score_delta", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column(
            "answered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["simulation_id"],
            ["simulations.id"],
            name="fk_simulation_answers_simulation_id_simulations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["simulation_question_id"],
            ["simulation_questions.id"],
            name=op.f("fk_simulation_answers_sim_question"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_simulation_answers"),
        sa.UniqueConstraint(
            "simulation_id",
            "simulation_question_id",
            name="uq_simulation_answers_sim_question",
        ),
    )

    # 16. llm_usage_logs
    op.create_table(
        "llm_usage_logs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("agent_role", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("tier", sa.String(length=24), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completion_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "estimated_cost_usd",
            sa.Numeric(precision=10, scale=6),
            server_default="0.000000",
            nullable=False,
        ),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cached", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "prompt_tokens >= 0",
            name=op.f("ck_llm_usage_logs_prompt_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "completion_tokens >= 0",
            name=op.f("ck_llm_usage_logs_completion_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "estimated_cost_usd >= 0.000000",
            name=op.f("ck_llm_usage_logs_estimated_cost_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_llm_usage_logs_exam_id_exams",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_llm_usage_logs_job_id_jobs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_llm_usage_logs"),
    )
    op.create_index("ix_llm_usage_logs_owner_id", "llm_usage_logs", ["owner_id"])
    op.create_index(
        "ix_llm_usage_owner_day",
        "llm_usage_logs",
        ["owner_id", sa.text("created_at DESC")],
    )
    op.create_index("ix_llm_usage_job", "llm_usage_logs", ["job_id"])
    op.create_index("ix_llm_usage_exam", "llm_usage_logs", ["exam_id"])

    # 17. agent_execution_traces
    op.create_table(
        "agent_execution_traces",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("exam_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("agent_role", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column(
            "retrieved_chunks_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "few_shot_question_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "tool_calls_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("raw_prompt_messages", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("structured_output_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("critic_verdict_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('success', 'rejected', 'error')",
            name=op.f("ck_agent_execution_traces_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["exam_id"],
            ["exams.id"],
            name="fk_agent_execution_traces_exam_id_exams",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name="fk_agent_execution_traces_job_id_jobs",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_agent_execution_traces"),
    )
    op.create_index("ix_agent_execution_traces_owner_id", "agent_execution_traces", ["owner_id"])
    op.create_index("ix_traces_job_step", "agent_execution_traces", ["job_id", "step_index"])
    op.create_index("ix_traces_created_at", "agent_execution_traces", ["created_at"])

    # RNF-02 strict grounding BEFORE INSERT trigger on question_citations
    op.execute(CITATION_GROUNDING_FUNCTION_SQL)
    op.execute(CITATION_GROUNDING_TRIGGER_SQL)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_validate_question_citation_grounding ON question_citations"
    )
    op.execute("DROP FUNCTION IF EXISTS validate_question_citation_grounding()")

    op.drop_table("agent_execution_traces")
    op.drop_table("llm_usage_logs")
    op.drop_table("simulation_answers")
    op.drop_table("question_citations")
    op.drop_table("simulation_questions")
    op.drop_table("simulations")
    op.drop_table("jobs")
    op.drop_table("past_question_topics")
    op.drop_table("past_questions")
    op.drop_table("chunk_topics")
    op.drop_table("document_chunks")
    op.drop_table("syllabus_topics")
    op.drop_table("documents")
    op.drop_table("llm_response_cache")
    op.drop_table("system_embedding_config")
    op.drop_table("stored_files")
    op.drop_table("exams")
