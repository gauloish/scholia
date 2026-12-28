"""FastAPI router exposing simulation creation, player execution, submission, and scholia review.

Implements Section 2.6 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.auth import CurrentUserId
from scholia.core.config import Settings
from scholia.core.dependencies import get_app_settings, get_simulation_service
from scholia.core.errors import ProblemDetail
from scholia.core.schemas import PaginatedResponse
from scholia.db.session import get_db_session
from scholia.modules.simulations.schemas import (
    SimulationAnswerPut,
    SimulationAnswerRead,
    SimulationCreate,
    SimulationCreateResponse,
    SimulationDetailRead,
    SimulationReviewDetail,
    SimulationSummaryRead,
)
from scholia.modules.simulations.service import SimulationService

router = APIRouter(tags=["simulations"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
SimulationServiceDep = Annotated[SimulationService, Depends(get_simulation_service)]
AppSettingsDep = Annotated[Settings, Depends(get_app_settings)]


@router.get(
    "/exams/{exam_id}/simulations",
    operation_id="listSimulations",
    response_model=PaginatedResponse[SimulationSummaryRead],
    responses={404: {"model": ProblemDetail}},
    summary="List paginated simulations for an exam",
)
async def list_simulations(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: SimulationServiceDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PaginatedResponse[SimulationSummaryRead]:
    """Return paginated simulation history for an owner-scoped exam.

    Args:
        exam_id (UUID): Owning exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (SimulationServiceDep): Domain simulation service.
        page (int, optional): 1-based page index (``>= 1``). Defaults to ``1``.
        page_size (int, optional): Items per page (``1..100``). Defaults to ``20``.

    Returns:
        PaginatedResponse[SimulationSummaryRead]: Paginated simulation history cards.
    """
    return await service.list_simulations(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/exams/{exam_id}/simulations",
    operation_id="createSimulation",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SimulationCreateResponse,
    responses={
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
        429: {"model": ProblemDetail},
        503: {"model": ProblemDetail},
    },
    summary="Pre-validate bibliography coverage and enqueue simulation generation",
)
async def create_simulation(
    exam_id: UUID,
    payload: SimulationCreate,
    owner_id: CurrentUserId,
    session: DbSession,
    service: SimulationServiceDep,
    settings: AppSettingsDep,
) -> SimulationCreateResponse:
    """Validate topic coverage (``RF-09``) and budget caps, then enqueue ``generate_simulation``.

    Args:
        exam_id (UUID): Owning exam UUID.
        payload (SimulationCreate): Requested topics, question count, format, and difficulty.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (SimulationServiceDep): Domain simulation service.
        settings (AppSettingsDep): Runtime settings providing default job retry ceiling.

    Returns:
        SimulationCreateResponse: Created ``simulation`` (``generating``) and ``job`` (``202``).
    """
    return await service.create_simulation(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
        data=payload,
        default_max_attempts=settings.job_default_max_attempts,
    )


@router.get(
    "/simulations/{simulation_id}",
    operation_id="getSimulation",
    response_model=SimulationDetailRead,
    responses={404: {"model": ProblemDetail}},
    summary="Get simulation detail with state-sensitive player or scholia review projection",
)
async def get_simulation(
    simulation_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: SimulationServiceDep,
) -> SimulationDetailRead:
    """Return leak-free player projection prior to submission or full review with scholia after.

    Args:
        simulation_id (UUID): Target simulation UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (SimulationServiceDep): Domain simulation service.

    Returns:
        SimulationDetailRead: ``SimulationPlayerDetail`` or ``SimulationReviewDetail``.
    """
    return await service.get_simulation(
        session,
        owner_id=owner_id,
        simulation_id=simulation_id,
    )


@router.post(
    "/simulations/{simulation_id}/start",
    operation_id="startSimulation",
    response_model=SimulationSummaryRead,
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
    },
    summary="Start a ready simulation (ready -> in_progress)",
)
async def start_simulation(
    simulation_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: SimulationServiceDep,
) -> SimulationSummaryRead:
    """Transition a ``ready`` simulation to ``in_progress`` and record ``started_at``.

    Args:
        simulation_id (UUID): Target simulation UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (SimulationServiceDep): Domain simulation service.

    Returns:
        SimulationSummaryRead: Updated simulation record.
    """
    return await service.start_simulation(
        session,
        owner_id=owner_id,
        simulation_id=simulation_id,
    )


@router.put(
    "/simulations/{simulation_id}/answers/{question_id}",
    operation_id="saveSimulationAnswer",
    response_model=SimulationAnswerRead,
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
        422: {"model": ProblemDetail},
    },
    summary="Save or update a student answer draft idempotently while in progress",
)
async def save_simulation_answer(
    simulation_id: UUID,
    question_id: UUID,
    payload: SimulationAnswerPut,
    owner_id: CurrentUserId,
    session: DbSession,
    service: SimulationServiceDep,
) -> SimulationAnswerRead:
    """Idempotently persist an answer selection or review flag while ``in_progress``.

    Args:
        simulation_id (UUID): Target simulation UUID.
        question_id (UUID): Target simulation question UUID.
        payload (SimulationAnswerPut): Selected answer and review flag.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (SimulationServiceDep): Domain simulation service.

    Returns:
        SimulationAnswerRead: Persisted draft answer state.
    """
    return await service.save_answer(
        session,
        owner_id=owner_id,
        simulation_id=simulation_id,
        question_id=question_id,
        data=payload,
    )


@router.post(
    "/simulations/{simulation_id}/submit",
    operation_id="submitSimulation",
    response_model=SimulationReviewDetail,
    responses={
        400: {"model": ProblemDetail},
        404: {"model": ProblemDetail},
    },
    summary="Submit an in-progress simulation, calculate scores, and unlock verifiable scholia",
)
async def submit_simulation(
    simulation_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: SimulationServiceDep,
) -> SimulationReviewDetail:
    """Finalize the simulation (``in_progress -> completed``), lock answers, and return review.

    Args:
        simulation_id (UUID): Target simulation UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (SimulationServiceDep): Domain simulation service.

    Returns:
        SimulationReviewDetail: Full graded review payload with verifiable scholia citations.
    """
    return await service.submit_simulation(
        session,
        owner_id=owner_id,
        simulation_id=simulation_id,
    )


@router.delete(
    "/simulations/{simulation_id}",
    operation_id="deleteSimulation",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"model": ProblemDetail}},
    summary="Delete a simulation and all its questions, citations, and answers",
)
async def delete_simulation(
    simulation_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: SimulationServiceDep,
) -> Response:
    """Delete an owner-scoped simulation and cascade all dependent records.

    Args:
        simulation_id (UUID): Target simulation UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (SimulationServiceDep): Domain simulation service.

    Returns:
        Response: Empty ``204 No Content`` response on success.
    """
    await service.delete_simulation(
        session,
        owner_id=owner_id,
        simulation_id=simulation_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
