"""High-level hybrid retriever implementing page-diversity caps and past-exam fallback.

Implements Section 5.2 of ``docs/specs/05-ingestion-and-rag.md``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from uuid import UUID

from scholia.ai.embeddings.protocol import EmbeddingService, UsageContext
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.retrieval.protocol import (
    HybridSearchQuery,
    RetrievedPoint,
    VectorStore,
)

DEFAULT_BIBLIOGRAPHY_CANDIDATES = 12
DEFAULT_BIBLIOGRAPHY_FINAL_LIMIT = 6
DEFAULT_MAX_CHUNKS_PER_PAGE = 3
MIN_DIRECT_TOPIC_CHUNKS = 2
DEFAULT_PAST_EXAM_LIMIT = 3


def apply_page_diversity(
    points: Sequence[RetrievedPoint],
    *,
    max_per_page: int = DEFAULT_MAX_CHUNKS_PER_PAGE,
    limit: int = DEFAULT_BIBLIOGRAPHY_FINAL_LIMIT,
) -> list[RetrievedPoint]:
    """Filter ranked bibliography chunks to enforce a maximum number of hits per source page.

    Preserves the incoming RRF score ordering while capping at most ``max_per_page`` chunks
    originating from the same ``(document_id, page_start)`` pair. Chunks without a recorded
    ``page_start`` (such as plain Markdown/text files) are not collapsed together.

    Args:
        points (Sequence[RetrievedPoint]): Ranked candidate chunks from hybrid search.
        max_per_page (int, optional): Maximum chunks permitted per ``(document_id, page_start)``
            pair. Defaults to ``3``.
        limit (int, optional): Maximum total chunks to select. Defaults to ``6``.

    Returns:
        list[RetrievedPoint]: Diversified top chunks preserving relative RRF ranking.

    Raises:
        ValueError: If ``max_per_page <= 0`` or ``limit < 0``.
    """
    if max_per_page <= 0:
        raise ValueError(f"max_per_page must be positive, got {max_per_page}.")
    if limit < 0:
        raise ValueError(f"limit must be non-negative, got {limit}.")
    if limit == 0:
        return []

    selected: list[RetrievedPoint] = []
    page_counts: Counter[tuple[str, int]] = Counter()

    for point in points:
        if len(selected) >= limit:
            break
        document_id = point.payload.get("document_id")
        page_start = point.payload.get("page_start")
        if document_id is not None and isinstance(page_start, int):
            page_key = (str(document_id), page_start)
            if page_counts[page_key] >= max_per_page:
                continue
            page_counts[page_key] += 1
        selected.append(point)

    return selected


class HybridRetriever:
    """Domain retrieval orchestrator over ``VectorStore``, ``EmbeddingService``, and BM25."""

    def __init__(
        self,
        *,
        vector_store: VectorStore,
        embedding_service: EmbeddingService,
        sparse_encoder: SparseBM25Encoder | None = None,
    ) -> None:
        """Initialize the hybrid retriever with abstract vector and embedding boundaries.

        Args:
            vector_store (VectorStore): Tenant-scoped hybrid vector store implementation.
            embedding_service (EmbeddingService): Dense query embedding service.
            sparse_encoder (SparseBM25Encoder | None, optional): Deterministic BM25 sparse
                encoder. Defaults to a standard ``SparseBM25Encoder()``.
        """
        self._vector_store = vector_store
        self._embedding_service = embedding_service
        self._sparse_encoder = sparse_encoder if sparse_encoder is not None else SparseBM25Encoder()

    async def search_bibliography(
        self,
        *,
        owner_id: UUID,
        exam_id: UUID,
        query_text: str,
        context: UsageContext,
        topic_ids: Sequence[UUID] = (),
        descendant_topic_ids: Sequence[UUID] = (),
        candidate_limit: int = DEFAULT_BIBLIOGRAPHY_CANDIDATES,
        final_limit: int = DEFAULT_BIBLIOGRAPHY_FINAL_LIMIT,
        max_per_page: int = DEFAULT_MAX_CHUNKS_PER_PAGE,
        exclude_point_ids: Sequence[UUID] = (),
    ) -> list[RetrievedPoint]:
        """Retrieve diversified active bibliographic chunks for question generation.

        When ``topic_ids`` yields fewer than ``2`` direct matches and ``descendant_topic_ids``
        provides additional child topics from the syllabus subtree, the query expands to include
        descendants before applying page diversity filtering.

        Args:
            owner_id (UUID): Mandatory tenant owner filter.
            exam_id (UUID): Mandatory exam scope filter.
            query_text (str): Topic/prompt query text to encode densely and lexically.
            context (UsageContext): Accounting metadata for dense query embedding calls.
            topic_ids (Sequence[UUID], optional): Primary target syllabus topic IDs.
            descendant_topic_ids (Sequence[UUID], optional): Child topic IDs used for subtree
                expansion when direct coverage has fewer than ``2`` chunks.
            candidate_limit (int, optional): Number of RRF candidates fetched before diversity
                filtering. Defaults to ``12``.
            final_limit (int, optional): Final chunk cap returned after diversity filtering.
                Defaults to ``6``.
            max_per_page (int, optional): Maximum chunks per ``(document_id, page_start)``.
                Defaults to ``3``.
            exclude_point_ids (Sequence[UUID], optional): Chunk IDs to exclude from results.

        Returns:
            list[RetrievedPoint]: Diversified bibliographic chunks ordered by RRF score.
        """
        dense_vector = await self._embedding_service.embed_query(query_text, context=context)
        sparse_vector = self._sparse_encoder.encode_query(query_text)

        primary_topics = list(dict.fromkeys(topic_ids))
        excluded = list(exclude_point_ids)

        candidates = await self._vector_store.hybrid_search(
            HybridSearchQuery(
                owner_id=owner_id,
                exam_id=exam_id,
                doc_type="bibliography",
                dense_vector=dense_vector,
                sparse_vector=sparse_vector,
                topic_ids=primary_topics,
                limit=candidate_limit,
                only_active=True,
                exclude_point_ids=excluded,
            )
        )

        if primary_topics and len(candidates) < MIN_DIRECT_TOPIC_CHUNKS and descendant_topic_ids:
            expanded_topics = list(dict.fromkeys([*primary_topics, *descendant_topic_ids]))
            if len(expanded_topics) > len(primary_topics):
                candidates = await self._vector_store.hybrid_search(
                    HybridSearchQuery(
                        owner_id=owner_id,
                        exam_id=exam_id,
                        doc_type="bibliography",
                        dense_vector=dense_vector,
                        sparse_vector=sparse_vector,
                        topic_ids=expanded_topics,
                        limit=candidate_limit,
                        only_active=True,
                        exclude_point_ids=excluded,
                    )
                )

        return apply_page_diversity(
            candidates,
            max_per_page=max_per_page,
            limit=final_limit,
        )

    async def search_past_questions(
        self,
        *,
        owner_id: UUID,
        exam_id: UUID,
        query_text: str,
        context: UsageContext,
        topic_ids: Sequence[UUID] = (),
        limit: int = DEFAULT_PAST_EXAM_LIMIT,
        exclude_point_ids: Sequence[UUID] = (),
    ) -> list[RetrievedPoint]:
        """Retrieve few-shot stylistic examples from active past exam questions.

        Always enforces ``is_active=True``, ``has_visual_dependency=False``, and
        ``has_correct_answer=True``. If filtering by ``topic_ids`` returns zero questions,
        automatically falls back to exam-wide active past questions to preserve board style.

        Args:
            owner_id (UUID): Mandatory tenant owner filter.
            exam_id (UUID): Mandatory exam scope filter.
            query_text (str): Topic/query text for semantic and lexical matching.
            context (UsageContext): Accounting metadata for dense query embedding calls.
            topic_ids (Sequence[UUID], optional): Preferred syllabus topic filter.
            limit (int, optional): Maximum few-shot examples to return. Defaults to ``3``.
            exclude_point_ids (Sequence[UUID], optional): Past question IDs to exclude.

        Returns:
            list[RetrievedPoint]: Ranked past-exam few-shot examples (may be empty if the exam
                has no eligible past questions).
        """
        dense_vector = await self._embedding_service.embed_query(query_text, context=context)
        sparse_vector = self._sparse_encoder.encode_query(query_text)

        primary_topics = list(dict.fromkeys(topic_ids))
        excluded = list(exclude_point_ids)

        results = await self._vector_store.hybrid_search(
            HybridSearchQuery(
                owner_id=owner_id,
                exam_id=exam_id,
                doc_type="past_exam",
                dense_vector=dense_vector,
                sparse_vector=sparse_vector,
                topic_ids=primary_topics,
                limit=limit,
                only_active=True,
                exclude_point_ids=excluded,
                exclude_visual_dependency=True,
                only_with_correct_answer=True,
            )
        )

        if primary_topics and not results:
            results = await self._vector_store.hybrid_search(
                HybridSearchQuery(
                    owner_id=owner_id,
                    exam_id=exam_id,
                    doc_type="past_exam",
                    dense_vector=dense_vector,
                    sparse_vector=sparse_vector,
                    topic_ids=[],
                    limit=limit,
                    only_active=True,
                    exclude_point_ids=excluded,
                    exclude_visual_dependency=True,
                    only_with_correct_answer=True,
                )
            )

        return results

    async def search_syllabus_topics(
        self,
        *,
        owner_id: UUID,
        exam_id: UUID,
        query_text: str,
        context: UsageContext,
        limit: int = 3,
    ) -> list[RetrievedPoint]:
        """Retrieve the closest indexed syllabus topics for automatic topic classification.

        Args:
            owner_id (UUID): Mandatory tenant owner filter.
            exam_id (UUID): Mandatory exam scope filter.
            query_text (str): Chunk or question text to match against syllabus topics.
            context (UsageContext): Accounting metadata for dense query embedding calls.
            limit (int, optional): Maximum topic matches to return. Defaults to ``3``.

        Returns:
            list[RetrievedPoint]: Top matching syllabus topic points ordered by RRF score.
        """
        dense_vector = await self._embedding_service.embed_query(query_text, context=context)
        sparse_vector = self._sparse_encoder.encode_query(query_text)
        return await self._vector_store.hybrid_search(
            HybridSearchQuery(
                owner_id=owner_id,
                exam_id=exam_id,
                doc_type="syllabus",
                dense_vector=dense_vector,
                sparse_vector=sparse_vector,
                limit=limit,
                only_active=True,
            )
        )
