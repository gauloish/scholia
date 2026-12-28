"""Domain service enforcing owner-scoped syllabus CRUD, anti-cycle checks, and batch reordering."""

from __future__ import annotations

from collections import deque
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.embeddings.protocol import EmbeddingService, UsageContext
from scholia.ai.embeddings.reindex import (
    build_syllabus_vector_point,
    format_syllabus_topic_text,
)
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.retrieval.protocol import VectorStore
from scholia.core.errors import InvalidStateTransitionError, ResourceNotFoundError
from scholia.db.base import utc_now
from scholia.db.models.exam import SyllabusTopic
from scholia.modules.exams.repository import ExamRepository
from scholia.modules.syllabus.repository import SyllabusRepository
from scholia.modules.syllabus.schemas import (
    MAX_TOPIC_DEPTH,
    SyllabusReorderRequest,
    SyllabusTopicCreate,
    SyllabusTopicNode,
    SyllabusTopicRead,
    SyllabusTopicUpdate,
)
from scholia.modules.syllabus.tree import build_syllabus_tree, compute_validated_depths


class SyllabusService:
    """Application service managing hierarchical exam syllabus trees and coverage metrics."""

    def __init__(
        self,
        *,
        syllabus_repository: SyllabusRepository | None = None,
        exam_repository: ExamRepository | None = None,
        vector_store: VectorStore | None = None,
        embedding_service: EmbeddingService | None = None,
        sparse_encoder: SparseBM25Encoder | None = None,
    ) -> None:
        """Initialize the syllabus service with exam ownership, topic repos, and vector boundaries.

        Args:
            syllabus_repository (SyllabusRepository | None, optional): Topic repository override.
                Defaults to a fresh ``SyllabusRepository``.
            exam_repository (ExamRepository | None, optional): Exam repository override used to
                verify ``owner_id`` isolation. Defaults to a fresh ``ExamRepository``.
            vector_store (VectorStore | None, optional): Optional vector store boundary for
                syllabus topic indexing and subtree purge post-commit.
            embedding_service (EmbeddingService | None, optional): Optional dense embedder used
                to upsert manual/edited syllabus topics when paired with ``vector_store``.
            sparse_encoder (SparseBM25Encoder | None, optional): Deterministic BM25 sparse
                encoder. Defaults to ``SparseBM25Encoder()``.
        """
        self._syllabus_repo = (
            syllabus_repository if syllabus_repository is not None else SyllabusRepository()
        )
        self._exam_repo = exam_repository if exam_repository is not None else ExamRepository()
        self._vector_store = vector_store
        self._embedding_service = embedding_service
        self._sparse_encoder = sparse_encoder if sparse_encoder is not None else SparseBM25Encoder()

    async def _sync_topic_vector(
        self,
        *,
        owner_id: UUID,
        topic: SyllabusTopic,
    ) -> None:
        """Upsert or patch the topic vector point in Qdrant post-commit when boundaries exist."""
        if self._vector_store is None:
            return
        if self._embedding_service is not None:
            text = format_syllabus_topic_text(
                code=topic.code,
                title=topic.title,
                description=topic.description,
            )
            dense = await self._embedding_service.embed_query(
                text,
                context=UsageContext(
                    owner_id=owner_id,
                    exam_id=topic.exam_id,
                    job_id=None,
                    agent_role="embedding",
                ),
            )
            point = build_syllabus_vector_point(
                owner_id=owner_id,
                topic=topic,
                dense_vector=dense,
                sparse_encoder=self._sparse_encoder,
            )
            await self._vector_store.upsert_points([point])
        else:
            await self._vector_store.update_payload(
                [topic.id],
                {"title": topic.title, "code": topic.code},
            )

    async def _require_owned_exam(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> None:
        """Verify that ``exam_id`` exists and belongs to ``owner_id``."""
        exam = await self._exam_repo.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

    async def get_tree(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
    ) -> list[SyllabusTopicNode]:
        """Return the full nested syllabus tree enriched with direct and subtree coverage counts.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Target exam UUID.

        Returns:
            list[SyllabusTopicNode]: Ordered nested syllabus root nodes.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)
        topics = await self._syllabus_repo.list_topics_for_exam(session, exam_id=exam_id)
        chunk_map, pq_map = await self._syllabus_repo.get_direct_coverage_maps(
            session,
            exam_id=exam_id,
        )
        return build_syllabus_tree(
            topics,
            direct_chunk_ids_by_topic=chunk_map,
            direct_past_question_ids_by_topic=pq_map,
        )

    async def create_topic(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        data: SyllabusTopicCreate,
    ) -> SyllabusTopicRead:
        """Manually create a syllabus topic while enforcing parent membership and ``depth <= 6``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            data (SyllabusTopicCreate): Validated creation payload.

        Returns:
            SyllabusTopicRead: Persisted topic record.

        Raises:
            ResourceNotFoundError: If ``exam_id`` or ``data.parent_id`` is not found.
            InvalidStateTransitionError: If creating the topic would exceed ``MAX_TOPIC_DEPTH``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)

        depth = 0
        if data.parent_id is not None:
            parent = await self._syllabus_repo.get_topic(
                session,
                exam_id=exam_id,
                topic_id=data.parent_id,
            )
            if parent is None:
                raise ResourceNotFoundError(
                    f"Parent syllabus topic '{data.parent_id}' was not found in exam '{exam_id}'."
                )
            depth = parent.depth + 1
            if depth > MAX_TOPIC_DEPTH:
                raise InvalidStateTransitionError(
                    f"Cannot create child under topic '{parent.id}': maximum syllabus depth "
                    f"of {MAX_TOPIC_DEPTH} would be exceeded."
                )

        order_index = (
            data.order_index
            if data.order_index is not None
            else await self._syllabus_repo.next_sibling_order_index(
                session,
                exam_id=exam_id,
                parent_id=data.parent_id,
            )
        )
        topic = await self._syllabus_repo.create_topic(
            session,
            exam_id=exam_id,
            parent_id=data.parent_id,
            code=data.code,
            title=data.title,
            description=data.description,
            order_index=order_index,
            depth=depth,
        )
        await session.commit()
        if self._vector_store is not None and self._embedding_service is not None:
            await self._sync_topic_vector(owner_id=owner_id, topic=topic)
        return SyllabusTopicRead.model_validate(topic)

    async def update_topic(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        topic_id: UUID,
        data: SyllabusTopicUpdate,
    ) -> SyllabusTopicRead:
        """Edit topic fields or reparent a subtree while enforcing acyclicity and ``depth <= 6``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            topic_id (UUID): Target topic UUID.
            data (SyllabusTopicUpdate): Partial update payload.

        Returns:
            SyllabusTopicRead: Updated topic record after committing the transaction.

        Raises:
            ResourceNotFoundError: If the exam, topic, or target parent does not exist.
            InvalidStateTransitionError: If reparenting creates a cycle or exceeds depth ``6``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)

        all_topics = await self._syllabus_repo.list_topics_for_exam(
            session,
            exam_id=exam_id,
            for_update=True,
        )
        topic_by_id = {topic.id: topic for topic in all_topics}
        target = topic_by_id.get(topic_id)
        if target is None:
            raise ResourceNotFoundError(
                f"Syllabus topic '{topic_id}' was not found in exam '{exam_id}'."
            )

        now = utc_now()
        if "parent_id" in data.model_fields_set and data.parent_id != target.parent_id:
            proposed_parents: dict[UUID, UUID | None] = {
                node.id: node.parent_id for node in all_topics
            }
            proposed_parents[topic_id] = data.parent_id
            validated_depths = compute_validated_depths(
                proposed_parents,
                max_depth=MAX_TOPIC_DEPTH,
            )
            target.parent_id = data.parent_id
            for node in all_topics:
                new_depth = validated_depths[node.id]
                if node.depth != new_depth:
                    node.depth = new_depth
                    node.updated_at = now

        for field_name in ("code", "title", "description", "order_index"):
            if field_name in data.model_fields_set:
                setattr(target, field_name, getattr(data, field_name))

        target.updated_at = now
        await session.flush()
        await session.commit()
        if self._vector_store is not None and (
            {"code", "title", "description"} & data.model_fields_set
        ):
            await self._sync_topic_vector(owner_id=owner_id, topic=target)
        return SyllabusTopicRead.model_validate(target)

    async def reorder_topics(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        data: SyllabusReorderRequest,
    ) -> list[SyllabusTopicNode]:
        """Atomically reposition and reorder a batch of syllabus topics in one transaction.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            data (SyllabusReorderRequest): Batch of ``(topic_id, parent_id, order_index)`` updates.

        Returns:
            list[SyllabusTopicNode]: Updated nested syllabus tree reflecting the new ordering.

        Raises:
            ResourceNotFoundError: If the exam, any listed topic, or any target parent is missing.
            InvalidStateTransitionError: If the resulting tree contains a cycle or exceeds depth 6.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)

        all_topics = await self._syllabus_repo.list_topics_for_exam(
            session,
            exam_id=exam_id,
            for_update=True,
        )
        topic_by_id = {topic.id: topic for topic in all_topics}

        for item in data.items:
            if item.topic_id not in topic_by_id:
                raise ResourceNotFoundError(
                    f"Syllabus topic '{item.topic_id}' was not found in exam '{exam_id}'."
                )

        proposed_parents: dict[UUID, UUID | None] = {node.id: node.parent_id for node in all_topics}
        for item in data.items:
            proposed_parents[item.topic_id] = item.parent_id

        validated_depths = compute_validated_depths(
            proposed_parents,
            max_depth=MAX_TOPIC_DEPTH,
        )

        now = utc_now()
        for item in data.items:
            node = topic_by_id[item.topic_id]
            node.parent_id = item.parent_id
            node.order_index = item.order_index
            node.updated_at = now

        for node in all_topics:
            new_depth = validated_depths[node.id]
            if node.depth != new_depth:
                node.depth = new_depth
                node.updated_at = now

        await session.flush()
        await session.commit()

        chunk_map, pq_map = await self._syllabus_repo.get_direct_coverage_maps(
            session,
            exam_id=exam_id,
        )
        return build_syllabus_tree(
            all_topics,
            direct_chunk_ids_by_topic=chunk_map,
            direct_past_question_ids_by_topic=pq_map,
        )

    async def delete_topic(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        topic_id: UUID,
    ) -> None:
        """Delete a syllabus topic and its entire descendant subtree.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            topic_id (UUID): Target topic UUID.

        Raises:
            ResourceNotFoundError: If the exam or topic does not exist for ``owner_id``.
        """
        await self._require_owned_exam(session, owner_id=owner_id, exam_id=exam_id)

        topic = await self._syllabus_repo.get_topic(
            session,
            exam_id=exam_id,
            topic_id=topic_id,
        )
        if topic is None:
            raise ResourceNotFoundError(
                f"Syllabus topic '{topic_id}' was not found in exam '{exam_id}'."
            )

        subtree_ids: list[UUID] = [topic.id]
        if self._vector_store is not None:
            all_topics = await self._syllabus_repo.list_topics_for_exam(
                session,
                exam_id=exam_id,
            )
            children_by_parent: dict[UUID | None, list[UUID]] = {}
            for node in all_topics:
                children_by_parent.setdefault(node.parent_id, []).append(node.id)
            queue: deque[UUID] = deque([topic.id])
            collected: list[UUID] = []
            while queue:
                current = queue.popleft()
                collected.append(current)
                queue.extend(children_by_parent.get(current, []))
            subtree_ids = collected

        await self._syllabus_repo.delete_topic(session, topic=topic)
        await session.commit()

        if self._vector_store is not None:
            await self._vector_store.delete_by_point_ids(subtree_ids)
