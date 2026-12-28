"""FastAPI router exposing owner-scoped study exam CRUD endpoints.

Implements Section 2.2 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.auth import CurrentUserId
from scholia.core.dependencies import get_exam_service
from scholia.core.errors import ProblemDetail
from scholia.core.schemas import PaginatedResponse
from scholia.db.session import get_db_session
from scholia.modules.exams.schemas import (
    ExamCreate,
    ExamDetail,
    ExamListItem,
    ExamRead,
    ExamUpdate,
)
from scholia.modules.exams.service import ExamService

router = APIRouter(prefix="/exams", tags=["exams"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
ExamServiceDep = Annotated[ExamService, Depends(get_exam_service)]


@router.get(
    "",
    operation_id="listExams",
    response_model=PaginatedResponse[ExamListItem],
    summary="List study exams with summary statistics",
)
async def list_exams(
    owner_id: CurrentUserId,
    session: DbSession,
    exam_service: ExamServiceDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[ExamListItem]:
    """Return a paginated list of owner-scoped study exams with summary counters.

    Args:
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        exam_service (ExamServiceDep): Domain exam service.
        page (int, optional): 1-based page number (``>= 1``). Defaults to ``1``.
        page_size (int, optional): Items per page (``1..100``). Defaults to ``20``.

    Returns:
        PaginatedResponse[ExamListItem]: Paginated exam list with counts and accuracy summary.
    """
    return await exam_service.list_exams(
        session,
        owner_id=owner_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "",
    operation_id="createExam",
    status_code=status.HTTP_201_CREATED,
    response_model=ExamRead,
    responses={422: {"model": ProblemDetail}},
    summary="Create a new study exam",
)
async def create_exam(
    payload: ExamCreate,
    owner_id: CurrentUserId,
    session: DbSession,
    exam_service: ExamServiceDep,
) -> ExamRead:
    """Create a new study exam configuration scoped to the current owner.

    Args:
        payload (ExamCreate): Validated exam metadata, language, and default scoring rules.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        exam_service (ExamServiceDep): Domain exam service.

    Returns:
        ExamRead: Newly created exam record.
    """
    return await exam_service.create_exam(session, owner_id=owner_id, data=payload)


@router.get(
    "/{exam_id}",
    operation_id="getExam",
    response_model=ExamDetail,
    responses={404: {"model": ProblemDetail}},
    summary="Get exam details and bibliographic coverage summary",
)
async def get_exam(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    exam_service: ExamServiceDep,
) -> ExamDetail:
    """Return full metadata, summary counters, and bibliography coverage for an exam.

    Args:
        exam_id (UUID): Target exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        exam_service (ExamServiceDep): Domain exam service.

    Returns:
        ExamDetail: Exam configuration enriched with summary stats and coverage metrics.
    """
    return await exam_service.get_exam(session, owner_id=owner_id, exam_id=exam_id)


@router.patch(
    "/{exam_id}",
    operation_id="updateExam",
    response_model=ExamRead,
    responses={
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
    },
    summary="Partially update exam metadata and scoring defaults",
)
async def update_exam(
    exam_id: UUID,
    payload: ExamUpdate,
    owner_id: CurrentUserId,
    session: DbSession,
    exam_service: ExamServiceDep,
) -> ExamRead:
    """Apply partial updates to an owner-scoped study exam.

    Args:
        exam_id (UUID): Target exam UUID.
        payload (ExamUpdate): Partial fields to modify.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        exam_service (ExamServiceDep): Domain exam service.

    Returns:
        ExamRead: Updated exam record.
    """
    return await exam_service.update_exam(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        data=payload,
    )


@router.delete(
    "/{exam_id}",
    operation_id="deleteExam",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"model": ProblemDetail}},
    summary="Delete an exam and its relational dependents",
)
async def delete_exam(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    exam_service: ExamServiceDep,
) -> Response:
    """Delete an owner-scoped study exam and cascade relational dependent rows.

    Args:
        exam_id (UUID): Target exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        exam_service (ExamServiceDep): Domain exam service.

    Returns:
        Response: Empty ``204 No Content`` response on success.
    """
    await exam_service.delete_exam(session, owner_id=owner_id, exam_id=exam_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
