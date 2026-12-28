"""Vector-point builders and ``reindex_embeddings`` asynchronous worker job handler.

Implements full Qdrant collection rebuild directly from PostgreSQL ground-truth tables
(``syllabus_topics``, ``document_chunks``, and ``past_questions``) as specified in
``docs/specs/05-ingestion-and-rag.md`` (Section 4.1).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.embeddings.guard import EmbeddingConfigGuard
from scholia.ai.embeddings.protocol import EmbeddingService, UsageContext
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.retrieval.protocol import VectorPoint, VectorStore
from scholia.db.models.document import (
    ChunkTopic,
    DocumentChunk,
    PastQuestion,
    PastQuestionTopic,
)
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.modules.jobs.runner import JobContext, JobHandler


def format_syllabus_topic_text(
    *,
    code: str | None,
    title: str,
    description: str | None,
) -> str:
    """Format a syllabus topic into a canonical text representation for embedding and BM25.

    Args:
        code (str | None): Optional hierarchical code (e.g., ``"1.2"``).
        title (str): Topic title.
        description (str | None): Optional detailed syllabus description.

    Returns:
        str: Concatenated text suitable for dense and sparse vectorization.
    """
    header = f"{code} - {title}" if code and code.strip() else title
    if description and description.strip():
        return f"{header}\n{description.strip()}"
    return header


def format_past_question_text(
    *,
    stem: str,
    options_json: Sequence[dict[str, Any]],
) -> str:
    """Format an atomic past-exam question (stem + alternatives) as a single indexable text.

    Preserves the 1:1 question vector invariant (``docs/specs/05-ingestion-and-rag.md`` §3.3).

    Args:
        stem (str): Complete question stem.
        options_json (Sequence[dict[str, Any]]): Ordered list of option dicts containing
            ``label`` and ``text`` keys.

    Returns:
        str: Combined stem and formatted option lines.
    """
    lines = [stem.strip()]
    for option in options_json:
        label = str(option.get("label", "")).strip()
        text = str(option.get("text", "")).strip()
        if label and text:
            lines.append(f"{label}) {text}")
        elif text:
            lines.append(text)
    return "\n".join(line for line in lines if line)


def build_syllabus_vector_point(
    *,
    owner_id: UUID,
    topic: SyllabusTopic,
    dense_vector: list[float],
    sparse_encoder: SparseBM25Encoder,
) -> VectorPoint:
    """Construct a canonical Qdrant ``VectorPoint`` for a ``SyllabusTopic`` row.

    Args:
        owner_id (UUID): Owning user identifier.
        topic (SyllabusTopic): Persisted syllabus topic ORM instance.
        dense_vector (list[float]): Dense embedding vector for the topic text.
        sparse_encoder (SparseBM25Encoder): Deterministic BM25 sparse encoder.

    Returns:
        VectorPoint: Point ready for ``VectorStore.upsert_points``.
    """
    text = format_syllabus_topic_text(
        code=topic.code,
        title=topic.title,
        description=topic.description,
    )
    payload: dict[str, Any] = {
        "owner_id": str(owner_id),
        "exam_id": str(topic.exam_id),
        "doc_type": "syllabus",
        "is_active": True,
        "title": topic.title,
        "code": topic.code,
    }
    if topic.source_document_id is not None:
        payload["document_id"] = str(topic.source_document_id)
    return VectorPoint(
        point_id=topic.id,
        dense_vector=dense_vector,
        sparse_vector=sparse_encoder.encode_document(text),
        payload=payload,
    )


def build_chunk_vector_point(
    *,
    owner_id: UUID,
    chunk: DocumentChunk,
    topic_ids: Sequence[UUID],
    dense_vector: list[float],
    sparse_encoder: SparseBM25Encoder,
) -> VectorPoint:
    """Construct a canonical Qdrant ``VectorPoint`` for a ``DocumentChunk`` row.

    Args:
        owner_id (UUID): Owning user identifier.
        chunk (DocumentChunk): Persisted bibliographic chunk ORM instance.
        topic_ids (Sequence[UUID]): Syllabus topic UUIDs linked via ``chunk_topics``.
        dense_vector (list[float]): Dense embedding vector for ``chunk.content``.
        sparse_encoder (SparseBM25Encoder): Deterministic BM25 sparse encoder.

    Returns:
        VectorPoint: Point ready for ``VectorStore.upsert_points``.
    """
    payload: dict[str, Any] = {
        "owner_id": str(owner_id),
        "exam_id": str(chunk.exam_id),
        "doc_type": "bibliography",
        "document_id": str(chunk.document_id),
        "topic_ids": [str(tid) for tid in topic_ids],
        "is_active": chunk.is_active,
        "work_title": chunk.work_title,
        "page_start": chunk.page_start,
    }
    return VectorPoint(
        point_id=chunk.id,
        dense_vector=dense_vector,
        sparse_vector=sparse_encoder.encode_document(chunk.content),
        payload=payload,
    )


def build_past_question_vector_point(
    *,
    owner_id: UUID,
    question: PastQuestion,
    topic_ids: Sequence[UUID],
    dense_vector: list[float],
    sparse_encoder: SparseBM25Encoder,
) -> VectorPoint:
    """Construct a canonical Qdrant ``VectorPoint`` for an atomic ``PastQuestion`` row.

    Args:
        owner_id (UUID): Owning user identifier.
        question (PastQuestion): Persisted past exam question ORM instance.
        topic_ids (Sequence[UUID]): Syllabus topic UUIDs linked via ``past_question_topics``.
        dense_vector (list[float]): Dense embedding vector for the complete question text.
        sparse_encoder (SparseBM25Encoder): Deterministic BM25 sparse encoder.

    Returns:
        VectorPoint: Point ready for ``VectorStore.upsert_points``.
    """
    text = format_past_question_text(
        stem=question.stem,
        options_json=question.options_json,
    )
    payload: dict[str, Any] = {
        "owner_id": str(owner_id),
        "exam_id": str(question.exam_id),
        "doc_type": "past_exam",
        "document_id": str(question.document_id),
        "topic_ids": [str(tid) for tid in topic_ids],
        "is_active": question.is_active,
        "has_visual_dependency": question.has_visual_dependency,
        "has_correct_answer": bool(question.correct_answer and question.correct_answer.strip()),
        "page_start": question.page_number,
        "board": question.board,
        "exam_year": question.exam_year,
    }
    return VectorPoint(
        point_id=question.id,
        dense_vector=dense_vector,
        sparse_vector=sparse_encoder.encode_document(text),
        payload=payload,
    )


@dataclass(frozen=True, slots=True)
class _ReindexSnapshot:
    """In-memory snapshot of PostgreSQL records queued for full vector reindexing."""

    topics: list[tuple[UUID, SyllabusTopic]]
    chunks: list[tuple[UUID, DocumentChunk, list[UUID]]]
    past_questions: list[tuple[UUID, PastQuestion, list[UUID]]]

    @property
    def total_items(self) -> int:
        """Return total number of vector points across all three knowledge types."""
        return len(self.topics) + len(self.chunks) + len(self.past_questions)


async def _load_reindex_snapshot(session: AsyncSession) -> _ReindexSnapshot:
    """Load all indexable syllabus topics, chunks, and past questions from PostgreSQL."""
    topic_rows = (
        await session.execute(
            select(Exam.owner_id, SyllabusTopic)
            .join(Exam, SyllabusTopic.exam_id == Exam.id)
            .order_by(SyllabusTopic.exam_id, SyllabusTopic.depth, SyllabusTopic.order_index)
        )
    ).all()
    topics: list[tuple[UUID, SyllabusTopic]] = [(row[0], row[1]) for row in topic_rows]

    chunk_rows = (
        await session.execute(
            select(Exam.owner_id, DocumentChunk)
            .join(Exam, DocumentChunk.exam_id == Exam.id)
            .order_by(DocumentChunk.document_id, DocumentChunk.chunk_index)
        )
    ).all()
    chunk_topic_rows = (
        await session.execute(select(ChunkTopic.chunk_id, ChunkTopic.topic_id))
    ).all()
    chunk_topics_map: dict[UUID, list[UUID]] = defaultdict(list)
    for chunk_id, topic_id in chunk_topic_rows:
        chunk_topics_map[chunk_id].append(topic_id)
    chunks: list[tuple[UUID, DocumentChunk, list[UUID]]] = [
        (row[0], row[1], chunk_topics_map.get(row[1].id, [])) for row in chunk_rows
    ]

    pq_rows = (
        await session.execute(
            select(Exam.owner_id, PastQuestion)
            .join(Exam, PastQuestion.exam_id == Exam.id)
            .order_by(PastQuestion.document_id, PastQuestion.created_at)
        )
    ).all()
    pq_topic_rows = (
        await session.execute(
            select(PastQuestionTopic.past_question_id, PastQuestionTopic.topic_id)
        )
    ).all()
    pq_topics_map: dict[UUID, list[UUID]] = defaultdict(list)
    for pq_id, topic_id in pq_topic_rows:
        pq_topics_map[pq_id].append(topic_id)
    past_questions: list[tuple[UUID, PastQuestion, list[UUID]]] = [
        (row[0], row[1], pq_topics_map.get(row[1].id, [])) for row in pq_rows
    ]

    return _ReindexSnapshot(
        topics=topics,
        chunks=chunks,
        past_questions=past_questions,
    )


def build_reindex_embeddings_handler(
    *,
    vector_store: VectorStore,
    embedding_service: EmbeddingService,
    sparse_encoder: SparseBM25Encoder | None = None,
    embedding_guard: EmbeddingConfigGuard | None = None,
) -> JobHandler:
    """Create the ``reindex_embeddings`` worker handler bound to abstract AI/vector boundaries.

    Args:
        vector_store (VectorStore): Target vector store whose collection will be rebuilt.
        embedding_service (EmbeddingService): Active dense embedding provider.
        sparse_encoder (SparseBM25Encoder | None, optional): Deterministic BM25 sparse encoder.
            Defaults to a fresh ``SparseBM25Encoder()``.
        embedding_guard (EmbeddingConfigGuard | None, optional): Guard used to sync
            ``system_embedding_config`` upon completion. Defaults to ``EmbeddingConfigGuard()``.

    Returns:
        JobHandler: Async handler compatible with ``JobWorker.register_handler``.
    """
    encoder = sparse_encoder if sparse_encoder is not None else SparseBM25Encoder()
    guard = embedding_guard if embedding_guard is not None else EmbeddingConfigGuard()

    async def handle_reindex_embeddings(ctx: JobContext) -> dict[str, Any]:
        """Recreate Qdrant collection, re-embed all PostgreSQL records, and sync config guard."""
        await ctx.check_cancelled()

        async with ctx.session_factory() as session:
            snapshot = await _load_reindex_snapshot(session)

        total_items = snapshot.total_items
        batch_size = ctx.settings.embedding_batch_size
        usage_context = UsageContext(
            owner_id=ctx.job.owner_id,
            exam_id=ctx.job.exam_id,
            job_id=ctx.job.id,
            agent_role="embedding",
        )

        await ctx.report_progress(
            current=0,
            total=total_items,
            stage_code="recreating_collection",
            stage_message="Recriando collection vetorial no Qdrant com a nova dimensionalidade.",
        )
        await vector_store.recreate_collection(embedding_service.dimensions)

        indexed = 0

        # 1. Reindex syllabus topics
        for start in range(0, len(snapshot.topics), batch_size):
            await ctx.check_cancelled()
            topic_batch = snapshot.topics[start : start + batch_size]
            texts = [
                format_syllabus_topic_text(
                    code=topic.code,
                    title=topic.title,
                    description=topic.description,
                )
                for _, topic in topic_batch
            ]
            vectors = await embedding_service.embed_texts(texts, context=usage_context)
            points = [
                build_syllabus_vector_point(
                    owner_id=owner_id,
                    topic=topic,
                    dense_vector=vector,
                    sparse_encoder=encoder,
                )
                for (owner_id, topic), vector in zip(topic_batch, vectors, strict=True)
            ]
            await vector_store.upsert_points(points)
            indexed += len(points)
            await ctx.report_progress(
                current=indexed,
                total=total_items,
                stage_code="reindexing_syllabus",
                stage_message=f"Reindexados {indexed} de {total_items} registros (tópicos).",
            )

        # 2. Reindex bibliographic chunks
        for start in range(0, len(snapshot.chunks), batch_size):
            await ctx.check_cancelled()
            chunk_batch = snapshot.chunks[start : start + batch_size]
            texts = [chunk.content for _, chunk, _ in chunk_batch]
            vectors = await embedding_service.embed_texts(texts, context=usage_context)
            points = [
                build_chunk_vector_point(
                    owner_id=owner_id,
                    chunk=chunk,
                    topic_ids=topic_ids,
                    dense_vector=vector,
                    sparse_encoder=encoder,
                )
                for (owner_id, chunk, topic_ids), vector in zip(chunk_batch, vectors, strict=True)
            ]
            await vector_store.upsert_points(points)
            indexed += len(points)
            await ctx.report_progress(
                current=indexed,
                total=total_items,
                stage_code="reindexing_bibliography",
                stage_message=f"Reindexados {indexed} de {total_items} registros (bibliografia).",
            )

        # 3. Reindex past exam questions (1 point = 1 complete question)
        for start in range(0, len(snapshot.past_questions), batch_size):
            await ctx.check_cancelled()
            pq_batch = snapshot.past_questions[start : start + batch_size]
            texts = [
                format_past_question_text(
                    stem=question.stem,
                    options_json=question.options_json,
                )
                for _, question, _ in pq_batch
            ]
            vectors = await embedding_service.embed_texts(texts, context=usage_context)
            points = [
                build_past_question_vector_point(
                    owner_id=owner_id,
                    question=question,
                    topic_ids=topic_ids,
                    dense_vector=vector,
                    sparse_encoder=encoder,
                )
                for (owner_id, question, topic_ids), vector in zip(pq_batch, vectors, strict=True)
            ]
            await vector_store.upsert_points(points)
            indexed += len(points)
            await ctx.report_progress(
                current=indexed,
                total=total_items,
                stage_code="reindexing_past_exams",
                stage_message=f"Reindexados {indexed} de {total_items} registros (provas antigas).",
            )

        await ctx.check_cancelled()
        async with ctx.session_factory() as session:
            await guard.sync_config(session, ctx.settings)
            await session.commit()

        await ctx.report_progress(
            current=total_items,
            total=total_items,
            stage_code="completed",
            stage_message="Reindexação de embeddings concluída com sucesso.",
        )

        return {
            "embedding_model": embedding_service.model_name,
            "embedding_dimensions": embedding_service.dimensions,
            "collection_name": ctx.settings.qdrant_collection_name,
            "syllabus_topics_indexed": len(snapshot.topics),
            "document_chunks_indexed": len(snapshot.chunks),
            "past_questions_indexed": len(snapshot.past_questions),
            "total_points_indexed": total_items,
        }

    return handle_reindex_embeddings
