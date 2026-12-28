"""Abstract ``VectorStore`` protocol and canonical hybrid search/point dataclasses.

Implements Section 5.4 of ``docs/specs/02-system-architecture.md``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID

VectorDocType = Literal["syllabus", "bibliography", "past_exam"]


@dataclass(frozen=True, slots=True)
class SparseVectorData:
    """Sparse lexical vector representation used for deterministic BM25 hybrid retrieval.

    Attributes:
        indices (list[int]): Unique sorted non-negative token bucket indices.
        values (list[float]): Term weights aligned positionally with ``indices``.
    """

    indices: list[int]
    values: list[float]


@dataclass(frozen=True, slots=True)
class VectorPoint:
    """Single point stored in the unified Qdrant collection.

    Attributes:
        point_id (UUID): Deterministic UUID matching the backing PostgreSQL entity ID.
        dense_vector (list[float]): Dense semantic embedding vector.
        sparse_vector (SparseVectorData): Sparse BM25 lexical vector.
        payload (dict[str, Any]): Filterable metadata containing ``owner_id``, ``exam_id``,
            and ``doc_type``.
    """

    point_id: UUID
    dense_vector: list[float]
    sparse_vector: SparseVectorData
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class HybridSearchQuery:
    """Tenant-isolated hybrid search specification combining dense and sparse vectors via RRF.

    Attributes:
        owner_id (UUID): Mandatory owner filter.
        exam_id (UUID): Mandatory exam tenant filter.
        doc_type (VectorDocType): Target knowledge type to retrieve.
        dense_vector (list[float]): Query dense embedding vector.
        sparse_vector (SparseVectorData): Query sparse BM25 vector.
        topic_ids (list[UUID]): Optional syllabus topic filter (matches any if non-empty).
        limit (int): Maximum number of fused results to return.
        only_active (bool): Restrict retrieval to active points (``is_active = True``).
        exclude_point_ids (list[UUID]): Optional point IDs to exclude from results.
        exclude_visual_dependency (bool): When ``True``, filters ``has_visual_dependency = False``
            (used for past-exam few-shot retrieval).
        only_with_correct_answer (bool): When ``True``, filters ``has_correct_answer = True``
            so few-shot examples always carry a verified answer key.
    """

    owner_id: UUID
    exam_id: UUID
    doc_type: VectorDocType
    dense_vector: list[float]
    sparse_vector: SparseVectorData
    topic_ids: list[UUID] = field(default_factory=list)
    limit: int = 8
    only_active: bool = True
    exclude_point_ids: list[UUID] = field(default_factory=list)
    exclude_visual_dependency: bool = False
    only_with_correct_answer: bool = False


@dataclass(frozen=True, slots=True)
class RetrievedPoint:
    """Single ranked result returned by a hybrid search query.

    Attributes:
        point_id (UUID): Identifier of the matched entity (chunk, topic, or past question).
        score (float): RRF fusion relevance score.
        payload (dict[str, Any]): Stored metadata payload for citation and tracing.
    """

    point_id: UUID
    score: float
    payload: dict[str, Any]


class VectorStore(Protocol):
    """Abstract vector database contract backed by Qdrant (local container or ``:memory:``)."""

    async def ensure_collection(self, dimensions: int) -> None:
        """Create or verify the unified collection, named vectors, and payload indexes.

        Args:
            dimensions (int): Expected dense vector size matching ``EmbeddingService.dimensions``.
        """
        ...

    async def recreate_collection(self, dimensions: int) -> None:
        """Drop and recreate the unified collection for full embedding model reindexing.

        Args:
            dimensions (int): New dense vector dimensionality.
        """
        ...

    async def upsert_points(self, points: Sequence[VectorPoint]) -> None:
        """Insert or update vector points idempotently in batches.

        Args:
            points (Sequence[VectorPoint]): Points containing dense/sparse vectors and metadata.
        """
        ...

    async def delete_by_document(self, owner_id: UUID, exam_id: UUID, document_id: UUID) -> None:
        """Delete all points belonging to a specific document within an exam.

        Args:
            owner_id (UUID): Owner scope filter.
            exam_id (UUID): Exam scope filter.
            document_id (UUID): Source document identifier to purge.
        """
        ...

    async def delete_by_exam(self, owner_id: UUID, exam_id: UUID) -> None:
        """Delete all vector points belonging to an exam.

        Args:
            owner_id (UUID): Owner scope filter.
            exam_id (UUID): Exam identifier to purge completely.
        """
        ...

    async def delete_by_point_ids(self, point_ids: Sequence[UUID]) -> None:
        """Delete specific vector points by their canonical entity UUIDs.

        Args:
            point_ids (Sequence[UUID]): Point identifiers to remove idempotently.
        """
        ...

    async def update_payload(
        self,
        point_ids: Sequence[UUID],
        payload_patch: dict[str, Any],
    ) -> None:
        """Partially update payload fields (such as ``is_active`` or ``topic_ids``) for points.

        Args:
            point_ids (Sequence[UUID]): Target point identifiers.
            payload_patch (dict[str, Any]): Key-value fields to merge into point payloads.
        """
        ...

    async def hybrid_search(self, query: HybridSearchQuery) -> list[RetrievedPoint]:
        """Execute dense + sparse RRF hybrid retrieval strictly scoped by owner and exam.

        Args:
            query (HybridSearchQuery): Vectors, tenant filters, and ranking limits.

        Returns:
            list[RetrievedPoint]: Ranked points ordered by descending fused score.
        """
        ...

    async def health_check(self) -> bool:
        """Verify vector store reachability for ``GET /api/v1/health``.

        Returns:
            bool: ``True`` if Qdrant is reachable and healthy, ``False`` otherwise.
        """
        ...
