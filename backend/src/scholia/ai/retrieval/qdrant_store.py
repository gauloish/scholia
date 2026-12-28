"""Qdrant implementation of the ``VectorStore`` protocol with hybrid RRF retrieval.

Implements Section 5 of ``docs/specs/05-ingestion-and-rag.md`` using a single
tenant-partitioned collection (``scholia_knowledge``) storing named ``dense``
(Cosine) and ``sparse`` (BM25 + Qdrant ``Modifier.IDF``) vectors.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from loguru import logger
from qdrant_client import QdrantClient, models

from scholia.ai.retrieval.protocol import (
    HybridSearchQuery,
    RetrievedPoint,
    VectorPoint,
)
from scholia.core.config import Settings

UPSERT_BATCH_SIZE = 64
MIN_PREFETCH_LIMIT = 24


class QdrantVectorStore:
    """Async-friendly Qdrant vector store adapter wrapping ``QdrantClient`` via worker threads.

    Works identically against a remote Qdrant container (``http://qdrant:6333``) and an
    in-process ``QdrantClient(":memory:")`` instance for deterministic zero-cost CI tests.
    """

    def __init__(
        self,
        *,
        collection_name: str = "scholia_knowledge",
        client: QdrantClient | None = None,
        url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: int = 30,
    ) -> None:
        """Initialize the Qdrant vector store adapter.

        Args:
            collection_name (str, optional): Target Qdrant collection name. Defaults to
                ``"scholia_knowledge"``.
            client (QdrantClient | None, optional): Pre-constructed ``QdrantClient`` instance
                (such as ``QdrantClient(":memory:")`` in tests). When omitted, a remote client
                is created using ``url`` and ``api_key``.
            url (str | None, optional): Remote Qdrant HTTP URL used when ``client`` is ``None``.
            api_key (str | None, optional): Optional Qdrant API key for remote authentication.
            timeout_seconds (int, optional): Network request timeout in seconds for remote calls.
                Defaults to ``30``.

        Raises:
            ValueError: If neither ``client`` nor ``url`` is provided.
        """
        if client is None and not url:
            raise ValueError("Either 'client' or 'url' must be provided to QdrantVectorStore.")

        self._collection_name = collection_name
        self._owns_client = client is None
        self._client: QdrantClient = (
            client
            if client is not None
            else QdrantClient(url=url, api_key=api_key, timeout=timeout_seconds)
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> QdrantVectorStore:
        """Construct a ``QdrantVectorStore`` from validated application ``Settings``.

        Args:
            settings (Settings): Application runtime settings containing Qdrant URL, API key,
                and collection name.

        Returns:
            QdrantVectorStore: Configured vector store connected to ``settings.qdrant_url``.
        """
        api_key = (
            settings.qdrant_api_key.get_secret_value().strip()
            if settings.qdrant_api_key is not None
            else None
        )
        return cls(
            collection_name=settings.qdrant_collection_name,
            url=settings.qdrant_url,
            api_key=api_key or None,
        )

    @property
    def collection_name(self) -> str:
        """Return the active Qdrant collection name."""
        return self._collection_name

    def close(self) -> None:
        """Close the underlying ``QdrantClient`` if this adapter owns its lifecycle."""
        if self._owns_client:
            try:
                self._client.close()
            except Exception as exc:  # pragma: no cover - defensive shutdown cleanup
                logger.warning("Failed to close Qdrant client cleanly: {}", exc)

    def _create_payload_indexes_sync(self) -> None:
        """Create canonical tenant and filter payload indexes on remote Qdrant servers."""
        if type(getattr(self._client, "_client", None)).__name__ == "QdrantLocal":
            # Local in-memory Qdrant evaluates payload filters directly without index tables.
            return

        index_specs: list[tuple[str, Any]] = [
            ("owner_id", models.PayloadSchemaType.KEYWORD),
            (
                "exam_id",
                models.KeywordIndexParams(
                    type=models.KeywordIndexType.KEYWORD,
                    is_tenant=True,
                ),
            ),
            ("doc_type", models.PayloadSchemaType.KEYWORD),
            ("document_id", models.PayloadSchemaType.KEYWORD),
            ("topic_ids", models.PayloadSchemaType.KEYWORD),
            ("is_active", models.PayloadSchemaType.BOOL),
            ("has_visual_dependency", models.PayloadSchemaType.BOOL),
            ("has_correct_answer", models.PayloadSchemaType.BOOL),
        ]
        for field_name, field_schema in index_specs:
            try:
                self._client.create_payload_index(
                    collection_name=self._collection_name,
                    field_name=field_name,
                    field_schema=field_schema,
                    wait=True,
                )
            except NotImplementedError:
                return

    def _ensure_collection_sync(self, dimensions: int) -> None:
        """Synchronously create or verify the unified collection and payload indexes."""
        if dimensions <= 0:
            raise ValueError(f"Dense vector dimensions must be positive, got {dimensions}.")

        if self._client.collection_exists(self._collection_name):
            info = self._client.get_collection(self._collection_name)
            vectors_cfg = info.config.params.vectors
            if isinstance(vectors_cfg, dict) and "dense" in vectors_cfg:
                existing_size = vectors_cfg["dense"].size
                if existing_size != dimensions:
                    raise ValueError(
                        f"Qdrant collection '{self._collection_name}' dense size "
                        f"({existing_size}) does not match expected dimensions ({dimensions})."
                    )
            self._create_payload_indexes_sync()
            return

        self._client.create_collection(
            collection_name=self._collection_name,
            vectors_config={
                "dense": models.VectorParams(
                    size=dimensions,
                    distance=models.Distance.COSINE,
                    on_disk=False,
                ),
            },
            sparse_vectors_config={
                "sparse": models.SparseVectorParams(
                    modifier=models.Modifier.IDF,
                ),
            },
            hnsw_config=models.HnswConfigDiff(m=0, payload_m=16),
            on_disk_payload=True,
        )
        self._create_payload_indexes_sync()

    async def ensure_collection(self, dimensions: int) -> None:
        """Create or verify the unified collection, named vectors, and payload indexes.

        Args:
            dimensions (int): Expected dense vector size matching ``EmbeddingService.dimensions``.

        Raises:
            ValueError: If ``dimensions <= 0`` or an existing collection has conflicting size.
        """
        await asyncio.to_thread(self._ensure_collection_sync, dimensions)

    def _recreate_collection_sync(self, dimensions: int) -> None:
        """Synchronously drop any existing collection and recreate it with ``dimensions``."""
        if self._client.collection_exists(self._collection_name):
            self._client.delete_collection(self._collection_name)
        self._ensure_collection_sync(dimensions)

    async def recreate_collection(self, dimensions: int) -> None:
        """Drop and recreate the unified collection for full embedding model reindexing.

        Args:
            dimensions (int): New dense vector dimensionality.
        """
        await asyncio.to_thread(self._recreate_collection_sync, dimensions)

    def _upsert_points_sync(self, points: Sequence[VectorPoint]) -> None:
        """Synchronously batch-upsert dense + sparse vector points into Qdrant."""
        if not points:
            return

        for start in range(0, len(points), UPSERT_BATCH_SIZE):
            batch = points[start : start + UPSERT_BATCH_SIZE]
            structs = [
                models.PointStruct(
                    id=str(point.point_id),
                    vector={
                        "dense": point.dense_vector,
                        "sparse": models.SparseVector(
                            indices=point.sparse_vector.indices,
                            values=point.sparse_vector.values,
                        ),
                    },
                    payload=point.payload,
                )
                for point in batch
            ]
            self._client.upsert(
                collection_name=self._collection_name,
                points=structs,
                wait=True,
            )

    async def upsert_points(self, points: Sequence[VectorPoint]) -> None:
        """Insert or update vector points idempotently in batches.

        Args:
            points (Sequence[VectorPoint]): Points containing dense/sparse vectors and metadata.
        """
        if not points:
            return
        await asyncio.to_thread(self._upsert_points_sync, list(points))

    def _delete_by_filter_sync(self, filter_obj: models.Filter) -> None:
        """Synchronously delete points matching ``filter_obj`` if the collection exists."""
        if not self._client.collection_exists(self._collection_name):
            return
        self._client.delete(
            collection_name=self._collection_name,
            points_selector=models.FilterSelector(filter=filter_obj),
            wait=True,
        )

    async def delete_by_document(self, owner_id: UUID, exam_id: UUID, document_id: UUID) -> None:
        """Delete all points belonging to a specific document within an exam.

        Args:
            owner_id (UUID): Owner scope filter.
            exam_id (UUID): Exam scope filter.
            document_id (UUID): Source document identifier to purge.
        """
        filter_obj = models.Filter(
            must=[
                models.FieldCondition(
                    key="owner_id",
                    match=models.MatchValue(value=str(owner_id)),
                ),
                models.FieldCondition(
                    key="exam_id",
                    match=models.MatchValue(value=str(exam_id)),
                ),
                models.FieldCondition(
                    key="document_id",
                    match=models.MatchValue(value=str(document_id)),
                ),
            ]
        )
        await asyncio.to_thread(self._delete_by_filter_sync, filter_obj)

    async def delete_by_exam(self, owner_id: UUID, exam_id: UUID) -> None:
        """Delete all vector points belonging to an exam.

        Args:
            owner_id (UUID): Owner scope filter.
            exam_id (UUID): Exam identifier to purge completely.
        """
        filter_obj = models.Filter(
            must=[
                models.FieldCondition(
                    key="owner_id",
                    match=models.MatchValue(value=str(owner_id)),
                ),
                models.FieldCondition(
                    key="exam_id",
                    match=models.MatchValue(value=str(exam_id)),
                ),
            ]
        )
        await asyncio.to_thread(self._delete_by_filter_sync, filter_obj)

    def _delete_by_point_ids_sync(self, point_ids: list[models.ExtendedPointId]) -> None:
        """Synchronously delete specific points by UUID string list."""
        if not point_ids or not self._client.collection_exists(self._collection_name):
            return
        self._client.delete(
            collection_name=self._collection_name,
            points_selector=models.PointIdsList(points=point_ids),
            wait=True,
        )

    async def delete_by_point_ids(self, point_ids: Sequence[UUID]) -> None:
        """Delete specific vector points by their canonical entity UUIDs.

        Args:
            point_ids (Sequence[UUID]): Point identifiers to remove idempotently.
        """
        if not point_ids:
            return
        ids: list[models.ExtendedPointId] = [str(pid) for pid in point_ids]
        await asyncio.to_thread(self._delete_by_point_ids_sync, ids)

    def _update_payload_sync(
        self,
        point_ids: list[models.ExtendedPointId],
        payload_patch: dict[str, Any],
    ) -> None:
        """Synchronously merge ``payload_patch`` into existing points."""
        if (
            not point_ids
            or not payload_patch
            or not self._client.collection_exists(self._collection_name)
        ):
            return
        # FilterSelector with HasIdCondition updates existing points idempotently without
        # raising 404 when a relational record has not yet been vectorized into Qdrant.
        self._client.set_payload(
            collection_name=self._collection_name,
            payload=payload_patch,
            points=models.FilterSelector(
                filter=models.Filter(must=[models.HasIdCondition(has_id=point_ids)])
            ),
            wait=True,
        )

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
        if not point_ids or not payload_patch:
            return
        ids: list[models.ExtendedPointId] = [str(pid) for pid in point_ids]
        await asyncio.to_thread(
            self._update_payload_sync,
            ids,
            dict(payload_patch),
        )

    def _build_search_filter(self, query: HybridSearchQuery) -> models.Filter:
        """Build the mandatory multi-tenant and domain filter for a hybrid search query."""
        must: list[models.Condition] = [
            models.FieldCondition(
                key="owner_id",
                match=models.MatchValue(value=str(query.owner_id)),
            ),
            models.FieldCondition(
                key="exam_id",
                match=models.MatchValue(value=str(query.exam_id)),
            ),
            models.FieldCondition(
                key="doc_type",
                match=models.MatchValue(value=query.doc_type),
            ),
        ]
        if query.only_active:
            must.append(
                models.FieldCondition(
                    key="is_active",
                    match=models.MatchValue(value=True),
                )
            )
        if query.topic_ids:
            must.append(
                models.FieldCondition(
                    key="topic_ids",
                    match=models.MatchAny(any=[str(tid) for tid in query.topic_ids]),
                )
            )
        if query.exclude_visual_dependency:
            must.append(
                models.FieldCondition(
                    key="has_visual_dependency",
                    match=models.MatchValue(value=False),
                )
            )
        if query.only_with_correct_answer:
            must.append(
                models.FieldCondition(
                    key="has_correct_answer",
                    match=models.MatchValue(value=True),
                )
            )

        must_not: list[models.Condition] = []
        if query.exclude_point_ids:
            must_not.append(
                models.HasIdCondition(has_id=[str(pid) for pid in query.exclude_point_ids])
            )

        return models.Filter(must=must, must_not=must_not or None)

    def _hybrid_search_sync(self, query: HybridSearchQuery) -> list[RetrievedPoint]:
        """Synchronously run a single RRF-fused dense + sparse ``query_points`` search."""
        if query.limit <= 0 or not self._client.collection_exists(self._collection_name):
            return []

        query_filter = self._build_search_filter(query)
        prefetch_limit = max(query.limit * 2, MIN_PREFETCH_LIMIT)

        if query.sparse_vector.indices:
            prefetch = [
                models.Prefetch(
                    query=query.dense_vector,
                    using="dense",
                    filter=query_filter,
                    limit=prefetch_limit,
                ),
                models.Prefetch(
                    query=models.SparseVector(
                        indices=query.sparse_vector.indices,
                        values=query.sparse_vector.values,
                    ),
                    using="sparse",
                    filter=query_filter,
                    limit=prefetch_limit,
                ),
            ]
            response = self._client.query_points(
                collection_name=self._collection_name,
                prefetch=prefetch,
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=query.limit,
                with_payload=True,
            )
        else:
            # Query contained no indexable lexical terms; fall back to pure dense search.
            response = self._client.query_points(
                collection_name=self._collection_name,
                query=query.dense_vector,
                using="dense",
                query_filter=query_filter,
                limit=query.limit,
                with_payload=True,
            )

        return [
            RetrievedPoint(
                point_id=UUID(str(point.id)),
                score=float(point.score),
                payload=dict(point.payload or {}),
            )
            for point in response.points
        ]

    async def hybrid_search(self, query: HybridSearchQuery) -> list[RetrievedPoint]:
        """Execute dense + sparse RRF hybrid retrieval strictly scoped by owner and exam.

        Args:
            query (HybridSearchQuery): Vectors, tenant filters, and ranking limits.

        Returns:
            list[RetrievedPoint]: Ranked points ordered by descending fused score.
        """
        return await asyncio.to_thread(self._hybrid_search_sync, query)

    def _health_check_sync(self) -> bool:
        """Synchronously probe Qdrant reachability via ``get_collections``."""
        try:
            self._client.get_collections()
        except Exception as exc:
            logger.warning("Qdrant health probe failed: {}", exc)
            return False
        return True

    async def health_check(self) -> bool:
        """Verify vector store reachability for ``GET /api/v1/health``.

        Returns:
            bool: ``True`` if Qdrant is reachable and responds cleanly, ``False`` otherwise.
        """
        return await asyncio.to_thread(self._health_check_sync)
