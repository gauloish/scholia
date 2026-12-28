"""FastAPI router exposing syllabus topic performance rollups and LLM usage analytics.

Implements Section 2.7 of ``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.core.auth import CurrentUserId
from scholia.core.config import Settings
from scholia.core.dependencies import get_analytics_service, get_app_settings
from scholia.core.errors import ProblemDetail
from scholia.db.session import get_db_session
from scholia.modules.analytics.schemas import (
    ExamTopicAnalyticsResponse,
    LLMUsageAnalyticsResponse,
)
from scholia.modules.analytics.service import AnalyticsService

router = APIRouter(tags=["analytics"])

DbSession = Annotated[AsyncSession, Depends(get_db_session)]
AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]
AppSettingsDep = Annotated[Settings, Depends(get_app_settings)]


@router.get(
    "/exams/{exam_id}/analytics/topics",
    operation_id="getExamTopicAnalytics",
    response_model=ExamTopicAnalyticsResponse,
    responses={404: {"model": ProblemDetail}},
    summary="Get hierarchical syllabus performance rollup and bibliography coverage",
)
async def get_exam_topic_analytics(
    exam_id: UUID,
    owner_id: CurrentUserId,
    session: DbSession,
    service: AnalyticsServiceDep,
) -> ExamTopicAnalyticsResponse:
    """Return nested syllabus performance metrics with direct counts and subtree rollups.

    Args:
        exam_id (UUID): Owning exam UUID.
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (AnalyticsServiceDep): Domain analytics service.

    Returns:
        ExamTopicAnalyticsResponse: Exam-wide summary, critical gap IDs, and topic tree.
    """
    return await service.get_exam_topic_analytics(
        session,
        owner_id=owner_id,
        exam_id=exam_id,
    )


@router.get(
    "/analytics/llm-usage",
    operation_id="getLlmUsageAnalytics",
    response_model=LLMUsageAnalyticsResponse,
    responses={404: {"model": ProblemDetail}},
    summary="Get owner-scoped LLM token consumption, cache efficiency, and daily UTC spend",
)
async def get_llm_usage_analytics(
    owner_id: CurrentUserId,
    session: DbSession,
    service: AnalyticsServiceDep,
    settings: AppSettingsDep,
    exam_id: Annotated[UUID | None, Query()] = None,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> LLMUsageAnalyticsResponse:
    """Return daily UTC spend versus ``MAX_DAILY_COST_USD`` and windowed usage breakdowns.

    Args:
        owner_id (CurrentUserId): Resolved local or authenticated owner UUID.
        session (DbSession): Request-scoped async database session.
        service (AnalyticsServiceDep): Domain analytics service.
        settings (AppSettingsDep): Runtime settings providing ``max_daily_cost_usd``.
        exam_id (UUID | None, optional): Optional exam UUID filter for windowed breakdowns.
            Defaults to ``None``.
        days (int, optional): Lookback window in days (``1..365``). Defaults to ``30``.

    Returns:
        LLMUsageAnalyticsResponse: Daily budget status, token totals, cache hit rate, and
            breakdowns by exam, ``agent_role``, and ``model``.
    """
    return await service.get_llm_usage_analytics(
        session,
        owner_id=owner_id,
        daily_cap_usd=settings.max_daily_cost_usd,
        exam_id=exam_id,
        days=days,
    )
