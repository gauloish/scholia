"""Pure hierarchical syllabus tree algorithms: anti-cycle validation, depth bounds, and rollups.

Keeping these graph algorithms side-effect-free makes them deterministic and directly unit
testable independently from SQLAlchemy sessions.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from uuid import UUID

from scholia.core.errors import InvalidStateTransitionError, ResourceNotFoundError
from scholia.db.models.exam import SyllabusTopic
from scholia.modules.syllabus.schemas import MAX_TOPIC_DEPTH, SyllabusTopicNode


def compute_validated_depths(
    parent_by_id: Mapping[UUID, UUID | None],
    *,
    max_depth: int = MAX_TOPIC_DEPTH,
) -> dict[UUID, int]:
    """Validate acyclicity, parent existence, and maximum nesting depth across a syllabus tree.

    Args:
        parent_by_id (Mapping[UUID, UUID | None]): Complete mapping of every topic UUID in an exam
            to its proposed ``parent_id`` (``None`` for roots).
        max_depth (int, optional): Maximum allowed depth (roots have depth ``0``).
            Defaults to ``MAX_TOPIC_DEPTH`` (``6``).

    Returns:
        dict[UUID, int]: Validated depth for every topic UUID in ``parent_by_id``.

    Raises:
        ResourceNotFoundError: If a non-null ``parent_id`` does not exist in ``parent_by_id``.
        InvalidStateTransitionError: If any node references itself, creates a cycle, or pushes
            itself or any descendant beyond ``max_depth``.
    """
    depths: dict[UUID, int] = {}

    for topic_id in parent_by_id:
        if topic_id in depths:
            continue

        chain: list[UUID] = []
        visiting: set[UUID] = set()
        current: UUID | None = topic_id

        while current is not None and current not in depths:
            if current in visiting:
                raise InvalidStateTransitionError(
                    "Cyclic syllabus hierarchy detected: a topic cannot be moved under itself "
                    "or one of its descendants."
                )
            visiting.add(current)
            chain.append(current)

            parent_id = parent_by_id[current]
            if parent_id == current:
                raise InvalidStateTransitionError(
                    f"Syllabus topic '{current}' cannot be set as its own parent."
                )
            if parent_id is not None and parent_id not in parent_by_id:
                raise ResourceNotFoundError(
                    f"Target parent syllabus topic '{parent_id}' was not found in this exam."
                )
            current = parent_id

        base_depth = -1 if current is None else depths[current]
        for ancestor_offset, node_id in enumerate(reversed(chain), start=1):
            node_depth = base_depth + ancestor_offset
            if node_depth > max_depth:
                raise InvalidStateTransitionError(
                    f"Syllabus hierarchy exceeds maximum allowed depth of {max_depth} "
                    f"(topic '{node_id}' would reach depth {node_depth})."
                )
            depths[node_id] = node_depth

    return depths


def build_syllabus_tree(
    topics: Sequence[SyllabusTopic],
    *,
    direct_chunk_ids_by_topic: Mapping[UUID, set[UUID]],
    direct_past_question_ids_by_topic: Mapping[UUID, set[UUID]],
) -> list[SyllabusTopicNode]:
    """Assemble an ordered nested syllabus tree with deduplicated subtree coverage rollups.

    Deduplicates chunk and past-question UUIDs across descendant subtrees so a single chunk
    linked to two sibling subtopics is counted once on their shared parent.

    Args:
        topics (Sequence[SyllabusTopic]): Flat list of all ``SyllabusTopic`` ORM rows for an exam.
        direct_chunk_ids_by_topic (Mapping[UUID, set[UUID]]): Mapping from topic UUID to distinct
            active ``document_chunks.id`` values linked directly to that topic.
        direct_past_question_ids_by_topic (Mapping[UUID, set[UUID]]): Mapping from topic UUID to
            distinct active ``past_questions.id`` values linked directly to that topic.

    Returns:
        list[SyllabusTopicNode]: Ordered root nodes containing recursively populated ``children``.
    """
    if not topics:
        return []

    topic_by_id: dict[UUID, SyllabusTopic] = {topic.id: topic for topic in topics}
    children_by_parent: dict[UUID | None, list[SyllabusTopic]] = defaultdict(list)

    for topic in topics:
        parent_key = topic.parent_id if topic.parent_id in topic_by_id else None
        children_by_parent[parent_key].append(topic)

    for siblings in children_by_parent.values():
        siblings.sort(key=lambda item: (item.order_index, item.created_at, str(item.id)))

    def _build_node(topic: SyllabusTopic) -> tuple[SyllabusTopicNode, set[UUID], set[UUID]]:
        direct_chunks = set(direct_chunk_ids_by_topic.get(topic.id, set()))
        subtree_chunks = set(direct_chunks)
        subtree_questions = set(direct_past_question_ids_by_topic.get(topic.id, set()))

        child_nodes: list[SyllabusTopicNode] = []
        for child in children_by_parent.get(topic.id, ()):
            child_node, child_chunks, child_questions = _build_node(child)
            child_nodes.append(child_node)
            subtree_chunks.update(child_chunks)
            subtree_questions.update(child_questions)

        node = SyllabusTopicNode(
            id=topic.id,
            parent_id=topic.parent_id,
            code=topic.code,
            title=topic.title,
            description=topic.description,
            order_index=topic.order_index,
            depth=topic.depth,
            direct_chunk_count=len(direct_chunks),
            total_chunk_count=len(subtree_chunks),
            past_question_count=len(subtree_questions),
            children=child_nodes,
        )
        return node, subtree_chunks, subtree_questions

    roots: list[SyllabusTopicNode] = []
    for root_topic in children_by_parent.get(None, ()):
        root_node, _, _ = _build_node(root_topic)
        roots.append(root_node)
    return roots
