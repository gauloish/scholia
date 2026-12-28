"""Pydantic schemas for hierarchical syllabus topics, manual CRUD, and batch reordering.

Implements Sections 2.3 and 3 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_TOPIC_DEPTH = 6


def _validate_topic_title(value: str) -> str:
    """Trim whitespace and enforce a non-empty syllabus topic title.

    Args:
        value (str): Raw topic title provided by the client.

    Returns:
        str: Trimmed non-empty topic title.

    Raises:
        ValueError: If the trimmed title is empty.
    """
    trimmed = value.strip()
    if not trimmed:
        raise ValueError("Syllabus topic title cannot be blank.")
    return trimmed


class SyllabusTopicNode(BaseModel):
    """Recursive syllabus tree node enriched with direct and subtree bibliographic coverage.

    Attributes:
        id (UUID): Unique syllabus topic identifier.
        parent_id (UUID | None): Parent topic UUID (``None`` for top-level disciplines).
        code (str | None): Optional syllabus numbering code (e.g., ``"2.1.3"``).
        title (str): Human-readable topic title.
        description (str | None): Optional detailed syllabus notes.
        order_index (int): Zero-based sort order among siblings.
        depth (int): Tree nesting depth (``0`` for roots, at most ``6``).
        direct_chunk_count (int): Distinct active bibliography chunks linked directly to this node.
        total_chunk_count (int): Distinct active bibliography chunks across this node and subtree.
        past_question_count (int): Distinct active past-exam questions across this node and subtree.
        children (list[SyllabusTopicNode]): Ordered nested child syllabus nodes.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_id: UUID | None
    code: str | None
    title: str
    description: str | None
    order_index: int
    depth: int
    direct_chunk_count: int
    total_chunk_count: int
    past_question_count: int
    children: list[SyllabusTopicNode] = Field(default_factory=list)


class SyllabusTopicRead(BaseModel):
    """Flat persisted representation of a single syllabus topic row.

    Attributes:
        id (UUID): Unique topic identifier.
        exam_id (UUID): Owning exam UUID.
        parent_id (UUID | None): Optional parent topic UUID.
        code (str | None): Optional syllabus numbering code.
        title (str): Topic title.
        description (str | None): Optional detailed syllabus description.
        order_index (int): Sort order among siblings.
        depth (int): Nesting depth (``0..6``).
        source_document_id (UUID | None): Source syllabus document UUID if AI-extracted.
        created_at (datetime): UTC creation timestamp.
        updated_at (datetime): Last UTC modification timestamp.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    exam_id: UUID
    parent_id: UUID | None
    code: str | None
    title: str
    description: str | None
    order_index: int
    depth: int
    source_document_id: UUID | None
    created_at: datetime
    updated_at: datetime


class SyllabusTopicCreate(BaseModel):
    """Payload to manually create a new node inside an exam's syllabus tree.

    Attributes:
        parent_id (UUID | None): Optional parent topic UUID within the same exam.
        code (str | None): Optional syllabus code (up to 40 characters).
        title (str): Required non-empty topic title (1-300 characters).
        description (str | None): Optional descriptive text for the topic.
        order_index (int | None): Optional explicit sibling position; appends after existing
            siblings when omitted.
    """

    parent_id: UUID | None = None
    code: str | None = Field(default=None, max_length=40)
    title: str = Field(min_length=1, max_length=300)
    description: str | None = None
    order_index: int | None = Field(default=None, ge=0)

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        """Trim and validate non-blank ``title``."""
        return _validate_topic_title(value)


class SyllabusTopicUpdate(BaseModel):
    """Partial update payload for ``PATCH /api/v1/exams/{exam_id}/syllabus/topics/{topic_id}``.

    Passing ``{"parent_id": null}`` promotes a subtopic to a root discipline. Non-nullable
    fields (``title`` and ``order_index``) reject explicit ``null`` values.

    Attributes:
        parent_id (UUID | None): New parent topic UUID (or ``None`` to move to root).
        code (str | None): Updated or cleared syllabus code.
        title (str | None): Updated non-blank title.
        description (str | None): Updated or cleared description.
        order_index (int | None): Updated non-negative sibling position.
    """

    parent_id: UUID | None = None
    code: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = None
    order_index: int | None = Field(default=None, ge=0)

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str | None) -> str | None:
        """Trim and validate ``title`` when provided."""
        if value is None:
            return None
        return _validate_topic_title(value)

    @model_validator(mode="after")
    def reject_null_on_required_fields(self) -> SyllabusTopicUpdate:
        """Reject explicit ``null`` values for non-nullable topic columns.

        Returns:
            SyllabusTopicUpdate: Validated partial update payload.

        Raises:
            ValueError: If ``title`` or ``order_index`` is explicitly supplied as ``None``.
        """
        for field_name in ("title", "order_index"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Field '{field_name}' cannot be null.")
        return self


class SyllabusReorderItem(BaseModel):
    """Single node repositioning instruction inside a batch syllabus reorder request.

    Attributes:
        topic_id (UUID): Identifier of the syllabus topic to move/reorder.
        parent_id (UUID | None): Target parent topic UUID (or ``None`` for root).
        order_index (int): New non-negative sort position among target siblings.
    """

    topic_id: UUID
    parent_id: UUID | None = None
    order_index: int = Field(ge=0)


class SyllabusReorderRequest(BaseModel):
    """Transactional batch reorder payload for ``POST /api/v1/exams/{exam_id}/syllabus/reorder``.

    Attributes:
        items (list[SyllabusReorderItem]): Non-empty list of unique topic repositioning tuples.
    """

    items: list[SyllabusReorderItem] = Field(min_length=1)

    @model_validator(mode="after")
    def reject_duplicate_topic_ids(self) -> SyllabusReorderRequest:
        """Ensure each ``topic_id`` appears at most once in the reorder batch.

        Returns:
            SyllabusReorderRequest: Validated reorder request.

        Raises:
            ValueError: If duplicate ``topic_id`` entries are present.
        """
        seen: set[UUID] = set()
        for item in self.items:
            if item.topic_id in seen:
                raise ValueError(f"Duplicate topic_id '{item.topic_id}' in reorder payload.")
            seen.add(item.topic_id)
        return self
