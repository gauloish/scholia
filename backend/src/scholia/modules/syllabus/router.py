"""FastAPI router exposing hierarchical syllabus tree retrieval, topic CRUD, and batch reorder.

Implements Section 2.3 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.auth import CurrentUserId
from scholia.core.dependencies import get_syllabus_service
from scholia.core.errors import ProblemDetail
from scholia.db.session import get_db_session
from scholia.modules.syllabus.schemas import (
    SyllabusReorderRequest,
    SyllabusTopicCreate,
    SyllabusTopicNode,
    SyllabusTopicRead,
    SyllabusTopicUpdate,
)
from scholia.modules.syllabus.service import SyllabusService

router = APIRouter(prefix="/exams/{exam_id}/syllabus", tags=["syllabus"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
SyllabusServiceDep = Annotated[SyllabusService, Depends(get_syllabus_service)]


@router.get(
    "",
    operation_id="getSyllabusTree",
    response_model=list[SyllabusTopicNode],
    responses={404: {"model": ProblemDetail}},
    summary="Get nested syllabus topic tree with bibliographic coverage counts",
)
async def get_syllabus_tree(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    syllabus_service: SyllabusServiceDep,
) -> list[SyllabusTopicNode]:
    """Return the full nested syllabus tree enriched with direct and aggregated coverage metrics.

    Args:
        exam_id (UUID): Owning exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        syllabus_service (SyllabusServiceDep): Domain syllabus service.

    Returns:
        list[SyllabusTopicNode]: Ordered root syllabus nodes with nested ``children``.
    """
    return await syllabus_service.get_tree(session, owner_id=owner_id, exam_id=exam_id)


@router.post(
    "/topics",
    operation_id="createSyllabusTopic",
    status_code=status.HTTP_201_CREATED,
    response_model=SyllabusTopicRead,
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
    },
    summary="Create a syllabus topic node manually",
)
async def create_syllabus_topic(
    exam_id: UUID,
    payload: SyllabusTopicCreate,
    owner_id: CurrentUserId,
    session: DbSession,
    syllabus_service: SyllabusServiceDep,
) -> SyllabusTopicRead:
    """Create a manual topic node inside an owner-scoped exam syllabus tree.

    Args:
        exam_id (UUID): Owning exam UUID.
        payload (SyllabusTopicCreate): Validated topic creation payload.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        syllabus_service (SyllabusServiceDep): Domain syllabus service.

    Returns:
        SyllabusTopicRead: Newly created syllabus topic record.
    """
    return await syllabus_service.create_topic(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        data=payload,
    )


@router.patch(
    "/topics/{topic_id}",
    operation_id="updateSyllabusTopic",
    response_model=SyllabusTopicRead,
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
    },
    summary="Update or reparent a syllabus topic node",
)
async def update_syllabus_topic(
    exam_id: UUID,
    topic_id: UUID,
    payload: SyllabusTopicUpdate,
    owner_id: CurrentUserId,
    session: DbSession,
    syllabus_service: SyllabusServiceDep,
) -> SyllabusTopicRead:
    """Edit topic metadata or reparent a subtree with anti-cycle and max-depth validation.

    Args:
        exam_id (UUID): Owning exam UUID.
        topic_id (UUID): Target syllabus topic UUID.
        payload (SyllabusTopicUpdate): Partial update payload.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        syllabus_service (SyllabusServiceDep): Domain syllabus service.

    Returns:
        SyllabusTopicRead: Updated syllabus topic record.
    """
    return await syllabus_service.update_topic(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        topic_id=topic_id,
        data=payload,
    )


@router.post(
    "/reorder",
    operation_id="reorderSyllabusTopics",
    response_model=list[SyllabusTopicNode],
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
    },
    summary="Atomically reorder and reparent a batch of syllabus topics",
)
async def reorder_syllabus_topics(
    exam_id: UUID,
    payload: SyllabusReorderRequest,
    owner_id: CurrentUserId,
    session: DbSession,
    syllabus_service: SyllabusServiceDep,
) -> list[SyllabusTopicNode]:
    """Reposition and reorder multiple syllabus topics inside a single database transaction.

    Args:
        exam_id (UUID): Owning exam UUID.
        payload (SyllabusReorderRequest): Batch of ``(topic_id, parent_id, order_index)`` items.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        syllabus_service (SyllabusServiceDep): Domain syllabus service.

    Returns:
        list[SyllabusTopicNode]: Updated nested syllabus tree after atomic reordering.
    """
    return await syllabus_service.reorder_topics(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        data=payload,
    )


@router.delete(
    "/topics/{topic_id}",
    operation_id="deleteSyllabusTopic",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"model": ProblemDetail}},
    summary="Delete a syllabus topic and its descendant subtree",
)
async def delete_syllabus_topic(
    exam_id: UUID,
    topic_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    syllabus_service: SyllabusServiceDep,
) -> Response:
    """Delete an owner-scoped syllabus topic and cascade-remove its descendant nodes.

    Args:
        exam_id (UUID): Owning exam UUID.
        topic_id (UUID): Target syllabus topic UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        syllabus_service (SyllabusServiceDep): Domain syllabus service.

    Returns:
        Response: Empty ``204 No Content`` response on success.
    """
    await syllabus_service.delete_topic(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        topic_id=topic_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
