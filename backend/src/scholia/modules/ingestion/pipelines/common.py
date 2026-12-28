"""Shared persistence, topic-path formatting, and auto-mapping helpers for ingestion pipelines."""

from __future__ import annotations

import math
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.ai.embeddings.protocol import EmbeddingService, UsageContext
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.retrieval.protocol import HybridSearchQuery, SparseVectorData, VectorStore
from scholia.db.base import DocumentStatus, utc_now
from scholia.db.models.document import Document, StoredFile
from scholia.db.models.exam import SyllabusTopic
from scholia.modules.jobs.errors import JobExecutionError

AUTO_TOPIC_SIMILARITY_THRESHOLD = 0.58
AUTO_TOPIC_TOP_K = 3


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute exact cosine similarity between two equal-length dense vectors.

    Args:
        vec_a (Sequence[float]): First dense embedding vector.
        vec_b (Sequence[float]): Second dense embedding vector.

    Returns:
        float: Cosine similarity in ``[-1.0, 1.0]``, or ``0.0`` if either norm is zero.
    """
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def build_topic_path_map(topics: Sequence[SyllabusTopic]) -> dict[UUID, str]:
    """Build full hierarchical path strings (``Discipline > Topic > Subtopic``) for each topic.

    Implements Section 3.1 (Step 3) of ``docs/specs/05-ingestion-and-rag.md`` so syllabus
    vectors carry full ancestral context during automatic chunk and question classification.

    Args:
        topics (Sequence[SyllabusTopic]): Flat collection of syllabus topics for one exam.

    Returns:
        dict[UUID, str]: Mapping from ``topic.id`` to canonical hierarchical text.
    """
    by_id: dict[UUID, SyllabusTopic] = {topic.id: topic for topic in topics}
    path_map: dict[UUID, str] = {}

    for topic in topics:
        chain: list[str] = []
        cursor: SyllabusTopic | None = topic
        visited: set[UUID] = set()
        while cursor is not None and cursor.id not in visited:
            visited.add(cursor.id)
            label = (
                f"{cursor.code.strip()} {cursor.title.strip()}"
                if cursor.code and cursor.code.strip()
                else cursor.title.strip()
            )
            chain.append(label)
            cursor = by_id.get(cursor.parent_id) if cursor.parent_id is not None else None
        chain.reverse()
        canonical = " > ".join(chain)
        if topic.description and topic.description.strip():
            canonical = f"{canonical}: {topic.description.strip()}"
        path_map[topic.id] = canonical

    return path_map


async def load_document_and_blob(
    session: AsyncSession,
    *,
    owner_id: UUID,
    document_id: UUID,
) -> tuple[Document, StoredFile]:
    """Load an owner-scoped ``Document`` and its primary ``StoredFile`` row for worker execution.

    Args:
        session (AsyncSession): Active database session.
        owner_id (UUID): Owner identifier from the claimed job.
        document_id (UUID): Document UUID from ``job.payload_json["document_id"]``.

    Returns:
        tuple[Document, StoredFile]: Loaded logical document and physical CAS file record.

    Raises:
        JobExecutionError: Non-retryable ``document_not_found`` if missing or owned by another.
    """
    stmt = (
        select(Document, StoredFile)
        .join(StoredFile, Document.stored_file_id == StoredFile.id)
        .where(Document.id == document_id, Document.owner_id == owner_id)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise JobExecutionError(
            "document_not_found",
            f"Document '{document_id}' was not found for owner '{owner_id}'.",
            retryable=False,
        )
    return row[0], row[1]


async def mark_document_status(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    document_id: UUID,
    status: DocumentStatus,
    error_message: str | None = None,
    total_pages: int | None = None,
    vlm_pages_used: int | None = None,
) -> None:
    """Persist an isolated status/metadata update on ``documents`` in its own transaction.

    Args:
        session_factory (async_sessionmaker[AsyncSession]): Session factory for isolated commits.
        document_id (UUID): Target document UUID.
        status (DocumentStatus): New document lifecycle status.
        error_message (str | None, optional): Error message when transitioning to ``failed``.
        total_pages (int | None, optional): Parsed total page count, if known.
        vlm_pages_used (int | None, optional): Count of VLM fallback pages used, if known.
    """
    async with session_factory() as session:
        doc = await session.get(Document, document_id)
        if doc is None:
            return
        doc.status = status.value
        doc.error_message = error_message
        if total_pages is not None:
            doc.total_pages = total_pages
        if vlm_pages_used is not None:
            doc.vlm_pages_used = vlm_pages_used
        doc.updated_at = utc_now()
        await session.commit()


async def resolve_topic_links_for_items(
    *,
    session: AsyncSession,
    owner_id: UUID,
    exam_id: UUID,
    default_topic_ids: Sequence[str],
    item_dense_vectors: Sequence[list[float]],
    item_sparse_vectors: Sequence[SparseVectorData],
    embedding_service: EmbeddingService,
    vector_store: VectorStore,
    usage_context: UsageContext,
    similarity_threshold: float = AUTO_TOPIC_SIMILARITY_THRESHOLD,
) -> list[list[tuple[UUID, str, float | None]]]:
    """Resolve manual or automatic syllabus topic associations for chunks or past questions.

    Implements the dual linking policy from ``docs/specs/05-ingestion-and-rag.md`` (§3.2 & §3.3):
    1. If ``default_topic_ids`` is non-empty, binds every item manually (``source="manual"``).
    2. Otherwise, queries top-3 indexed syllabus topics via ``VectorStore.hybrid_search`` and
       links topics whose exact dense cosine similarity meets ``similarity_threshold`` (``0.58``),
       recording ``source="auto"`` and ``similarity_score``.

    Args:
        session (AsyncSession): Active database session to load exam syllabus topics.
        owner_id (UUID): Mandatory tenant owner filter.
        exam_id (UUID): Exam scope filter.
        default_topic_ids (Sequence[str]): Pre-selected topic UUID strings from ``Document``.
        item_dense_vectors (Sequence[list[float]]): Dense vectors of items being indexed.
        item_sparse_vectors (Sequence[SparseVectorData]): Sparse BM25 vectors of items.
        embedding_service (EmbeddingService): Dense embedder used for exact cosine comparison
            against exam syllabus topics.
        vector_store (VectorStore): Hybrid vector store holding ``doc_type="syllabus"`` points.
        usage_context (UsageContext): Accounting context for topic embedding lookup.
        similarity_threshold (float, optional): Minimum cosine similarity for auto-linking.
            Defaults to ``0.58``.

    Returns:
        list[list[tuple[UUID, str, float | None]]]: Per-item list of
            ``(topic_id, source, similarity_score)`` tuples.
    """
    if not item_dense_vectors:
        return []

    topics = list(
        (
            await session.scalars(
                select(SyllabusTopic)
                .where(SyllabusTopic.exam_id == exam_id)
                .order_by(SyllabusTopic.depth.asc(), SyllabusTopic.order_index.asc())
            )
        ).all()
    )
    valid_topic_ids = {topic.id for topic in topics}

    manual_ids: list[UUID] = []
    for raw_tid in default_topic_ids:
        try:
            parsed_tid = UUID(str(raw_tid))
        except ValueError:
            continue
        if parsed_tid in valid_topic_ids and parsed_tid not in manual_ids:
            manual_ids.append(parsed_tid)

    if manual_ids:
        manual_links = [(tid, "manual", None) for tid in manual_ids]
        return [list(manual_links) for _ in item_dense_vectors]

    if not topics:
        return [[] for _ in item_dense_vectors]

    path_map = build_topic_path_map(topics)
    ordered_topic_ids = [topic.id for topic in topics]
    topic_texts = [path_map[tid] for tid in ordered_topic_ids]
    topic_vectors = await embedding_service.embed_texts(topic_texts, context=usage_context)
    topic_vec_by_id = dict(zip(ordered_topic_ids, topic_vectors, strict=True))

    resolved: list[list[tuple[UUID, str, float | None]]] = []
    for dense_vec, sparse_vec in zip(item_dense_vectors, item_sparse_vectors, strict=True):
        hits = await vector_store.hybrid_search(
            HybridSearchQuery(
                owner_id=owner_id,
                exam_id=exam_id,
                doc_type="syllabus",
                dense_vector=dense_vec,
                sparse_vector=sparse_vec,
                limit=AUTO_TOPIC_TOP_K,
                only_active=True,
            )
        )
        item_links: list[tuple[UUID, str, float | None]] = []
        seen: set[UUID] = set()
        for hit in hits:
            if hit.point_id in seen or hit.point_id not in topic_vec_by_id:
                continue
            sim = cosine_similarity(dense_vec, topic_vec_by_id[hit.point_id])
            if sim >= similarity_threshold:
                seen.add(hit.point_id)
                item_links.append((hit.point_id, "auto", round(sim, 4)))
        resolved.append(item_links)

    return resolved


def encode_sparse_batch(
    texts: Sequence[str],
    encoder: SparseBM25Encoder,
) -> list[SparseVectorData]:
    """Encode a sequence of document texts into BM25 sparse vectors.

    Args:
        texts (Sequence[str]): Ordered document/topic/question texts.
        encoder (SparseBM25Encoder): Deterministic BM25 sparse encoder.

    Returns:
        list[SparseVectorData]: Sparse vectors aligned positionally with ``texts``.
    """
    return [encoder.encode_document(text) for text in texts]
