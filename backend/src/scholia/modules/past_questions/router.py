"""FastAPI router exposing lightweight curation endpoints for past-exam questions (RF-07).

Implements Section 2.5 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.auth import CurrentUserId
from scholia.core.dependencies import get_past_question_service
from scholia.core.errors import ProblemDetail
from scholia.core.schemas import PaginatedResponse
from scholia.db.session import get_db_session
from scholia.modules.past_questions.schemas import PastQuestionRead, PastQuestionUpdate
from scholia.modules.past_questions.service import PastQuestionService

router = APIRouter(prefix="/exams/{exam_id}/past-questions", tags=["past-questions"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
PastQuestionServiceDep = Annotated[PastQuestionService, Depends(get_past_question_service)]


@router.get(
    "",
    operation_id="listPastQuestions",
    response_model=PaginatedResponse[PastQuestionRead],
    responses={404: {"model": ProblemDetail}},
    summary="List extracted past-exam questions for curation",
)
async def list_past_questions(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: PastQuestionServiceDep,
    document_id: Annotated[UUID | None, Query()] = None,
    topic_id: Annotated[UUID | None, Query()] = None,
    board: Annotated[str | None, Query()] = None,
    exam_year: Annotated[int | None, Query(ge=1990, le=2100)] = None,
    is_active: Annotated[bool | None, Query()] = None,
    has_visual_dependency: Annotated[bool | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[PastQuestionRead]:
    """Return a paginated, filterable list of extracted past-exam questions for ``exam_id``.

    Args:
        exam_id (UUID): Owning exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (PastQuestionServiceDep): Past-question curation service.
        document_id (UUID | None, optional): Filter by source document UUID.
        topic_id (UUID | None, optional): Filter by linked syllabus topic UUID.
        board (str | None, optional): Filter by examination board name.
        exam_year (int | None, optional): Filter by exam year (``1990..2100``).
        is_active (bool | None, optional): Filter by curation active flag.
        has_visual_dependency (bool | None, optional): Filter by visual dependency flag.
        q (str | None, optional): Substring search query across question stem/number.
        page (int, optional): 1-based page number (``>= 1``). Defaults to ``1``.
        page_size (int, optional): Items per page (``1..100``). Defaults to ``20``.

    Returns:
        PaginatedResponse[PastQuestionRead]: Paginated extracted past-exam questions.
    """
    return await service.list_questions(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=document_id,
        topic_id=topic_id,
        board=board,
        exam_year=exam_year,
        is_active=is_active,
        has_visual_dependency=has_visual_dependency,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{question_id}",
    operation_id="getPastQuestion",
    response_model=PastQuestionRead,
    responses={404: {"model": ProblemDetail}},
    summary="Get full detail of an extracted past-exam question",
)
async def get_past_question(
    exam_id: UUID,
    question_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: PastQuestionServiceDep,
) -> PastQuestionRead:
    """Return complete metadata, options, topic links, and derived figures for one question.

    Args:
        exam_id (UUID): Owning exam UUID.
        question_id (UUID): Target past question UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (PastQuestionServiceDep): Past-question curation service.

    Returns:
        PastQuestionRead: Complete past-exam question payload.
    """
    return await service.get_question(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        question_id=question_id,
    )


@router.patch(
    "/{question_id}",
    operation_id="updatePastQuestion",
    response_model=PastQuestionRead,
    responses={
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
    },
    summary="Curate a past-exam question and synchronize Qdrant immediately",
)
async def update_past_question(
    exam_id: UUID,
    question_id: UUID,
    payload: PastQuestionUpdate,
    owner_id: CurrentUserId,
    session: DbSession,
    service: PastQuestionServiceDep,
) -> PastQuestionRead:
    """Apply partial curation edits and propagate changes immediately to Qdrant.

    Args:
        exam_id (UUID): Owning exam UUID.
        question_id (UUID): Target past question UUID.
        payload (PastQuestionUpdate): Partial curation payload (stem, options, answer, toggle).
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (PastQuestionServiceDep): Past-question curation service.

    Returns:
        PastQuestionRead: Updated past-exam question record.
    """
    return await service.update_question(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        question_id=question_id,
        data=payload,
    )


@router.delete(
    "/{question_id}",
    operation_id="deletePastQuestion",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"model": ProblemDetail}},
    summary="Delete a past-exam question from PostgreSQL and Qdrant",
)
async def delete_past_question(
    exam_id: UUID,
    question_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: PastQuestionServiceDep,
) -> Response:
    """Delete a past-exam question from PostgreSQL and remove its Qdrant vector point.

    Args:
        exam_id (UUID): Owning exam UUID.
        question_id (UUID): Target past question UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (PastQuestionServiceDep): Past-question curation service.

    Returns:
        Response: Empty ``204 No Content`` response on success.
    """
    await service.delete_question(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        question_id=question_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
