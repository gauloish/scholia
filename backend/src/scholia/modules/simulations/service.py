"""Domain service orchestrating simulation pre-validation, lifecycle, autosave, and submission.

Implements ``RF-09`` through ``RF-12`` and Section 2.6 of
``docs/specs/04-api-and-frontend-contract.md``.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from scholia.ai.embeddings.guard import EmbeddingConfigGuard
from scholia.ai.llm.budget import BudgetGuard
from scholia.core.config import Settings
from scholia.core.errors import (
    InsufficientBibliographyError,
    InvalidStateTransitionError,
    ResourceNotFoundError,
)
from scholia.core.schemas import PaginatedResponse
from scholia.db.base import JobType, SimulationStatus, utc_now
from scholia.modules.exams.repository import ExamRepository
from scholia.modules.jobs.repository import JobRepository
from scholia.modules.jobs.schemas import JobRead
from scholia.modules.simulations.repository import SimulationRepository
from scholia.modules.simulations.schemas import (
    SimulationAnswerPut,
    SimulationAnswerRead,
    SimulationCreate,
    SimulationCreateResponse,
    SimulationDetailRead,
    SimulationPlayerDetail,
    SimulationQuestionPlayer,
    SimulationQuestionReview,
    SimulationReviewDetail,
    SimulationSummaryRead,
)
from scholia.modules.simulations.scoring import (
    QuestionAnswerInput,
    ScoreFormat,
    score_simulation,
)


class SimulationService:
    """Application service managing simulation pre-validation, player state, and scholia review."""

    def __init__(
        self,
        *,
        simulation_repository: SimulationRepository | None = None,
        exam_repository: ExamRepository | None = None,
        job_repository: JobRepository | None = None,
        budget_guard: BudgetGuard | None = None,
        embedding_guard: EmbeddingConfigGuard | None = None,
        settings: Settings | None = None,
    ) -> None:
        """Initialize the simulation service with repositories and operational guards.

        Args:
            simulation_repository (SimulationRepository | None, optional): Repository override.
                Defaults to ``SimulationRepository()``.
            exam_repository (ExamRepository | None, optional): Exam ownership repository.
                Defaults to ``ExamRepository()``.
            job_repository (JobRepository | None, optional): Async job queue repository.
                Defaults to ``JobRepository()``.
            budget_guard (BudgetGuard | None, optional): Daily spend guard enforcing ``429``
                prior to enqueueing a simulation generation job.
            embedding_guard (EmbeddingConfigGuard | None, optional): Embedding compatibility guard
                enforcing ``503 embedding_config_mismatch`` before generation.
            settings (Settings | None, optional): Runtime settings paired with guards.
        """
        self._sim_repo = (
            simulation_repository if simulation_repository is not None else SimulationRepository()
        )
        self._exam_repo = exam_repository if exam_repository is not None else ExamRepository()
        self._job_repo = job_repository if job_repository is not None else JobRepository()
        self._budget_guard = budget_guard
        self._embedding_guard = embedding_guard
        self._settings = settings

    async def list_simulations(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedResponse[SimulationSummaryRead]:
        """Return paginated simulation history for an owner-scoped exam.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            page (int, optional): 1-based page number. Defaults to ``1``.
            page_size (int, optional): Page size limit. Defaults to ``20``.

        Returns:
            PaginatedResponse[SimulationSummaryRead]: Paginated simulation summaries.

        Raises:
            ResourceNotFoundError: If ``exam_id`` does not exist or belongs to another owner.
        """
        exam = await self._exam_repo.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

        sims, total = await self._sim_repo.list_simulations(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            page=page,
            page_size=page_size,
        )
        return PaginatedResponse.create(
            items=[SimulationSummaryRead.from_orm_simulation(sim) for sim in sims],
            total=total,
            page=page,
            page_size=page_size,
        )

    async def create_simulation(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        data: SimulationCreate,
        default_max_attempts: int = 3,
    ) -> SimulationCreateResponse:
        """Pre-validate bibliography coverage and daily budget, then enqueue generation (``202``).

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            data (SimulationCreate): Validated simulation configuration payload.
            default_max_attempts (int, optional): Job retry ceiling. Defaults to ``3``.

        Returns:
            SimulationCreateResponse: Created ``Simulation`` (``generating``) and ``Job``.

        Raises:
            EmbeddingConfigMismatchError: ``503`` if ``.env`` diverges from vector config.
            ResourceNotFoundError: ``404`` if ``exam_id`` or any listed ``topic_ids`` are missing.
            InsufficientBibliographyError: ``422`` with ``meta.uncovered_topic_ids`` when any
                selected topic (and its subtree) lacks active indexed bibliography chunks.
            BudgetExceededError: ``429`` if daily UTC spend already reached ``MAX_DAILY_COST_USD``.
        """
        if self._embedding_guard is not None and self._settings is not None:
            await self._embedding_guard.assert_aligned(session, self._settings)

        exam = await self._exam_repo.get_by_id(session, owner_id=owner_id, exam_id=exam_id)
        if exam is None:
            raise ResourceNotFoundError(f"Exam '{exam_id}' was not found.")

        missing_ids, uncovered_ids = await self._sim_repo.validate_topic_bibliography_coverage(
            session,
            exam_id=exam_id,
            topic_ids=data.topic_ids,
        )
        if missing_ids:
            raise ResourceNotFoundError(
                f"One or more syllabus topics were not found in exam '{exam_id}'.",
                meta={"missing_topic_ids": [str(tid) for tid in missing_ids]},
            )
        if uncovered_ids:
            raise InsufficientBibliographyError(
                "One or more selected syllabus topics have no active indexed bibliography chunks.",
                meta={"uncovered_topic_ids": [str(tid) for tid in uncovered_ids]},
            )

        if self._budget_guard is not None:
            await self._budget_guard.enforce_budget(session, owner_id=owner_id)

        resolved_format = (
            data.question_format
            if data.question_format is not None
            else exam.default_question_format
        )
        job = await self._job_repo.create_job(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            job_type=JobType.GENERATE_SIMULATION,
            payload_json={},
            max_attempts=default_max_attempts,
            stage_code="queued",
            stage_message=f"Geração do simulado '{data.title.strip()}' enfileirada.",
        )
        simulation = await self._sim_repo.create_simulation(
            session,
            owner_id=owner_id,
            exam_id=exam_id,
            job_id=job.id,
            title=data.title,
            question_format=resolved_format,
            options_count=exam.options_count,
            wrong_answer_penalty=exam.wrong_answer_penalty,
            allow_blank=exam.allow_blank,
            requested_question_count=data.question_count,
            difficulty=data.difficulty,
            use_past_exam_style=data.use_past_exam_style,
            selected_topic_ids=data.topic_ids,
            time_limit_minutes=data.time_limit_minutes,
        )
        job.payload_json = {"simulation_id": str(simulation.id)}
        await session.flush()
        await session.commit()

        return SimulationCreateResponse(
            simulation=SimulationSummaryRead.from_orm_simulation(simulation),
            job=JobRead.model_validate(job),
        )

    async def get_simulation(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        simulation_id: UUID,
    ) -> SimulationDetailRead:
        """Return state-sensitive simulation detail (player without keys vs. review with scholia).

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            simulation_id (UUID): Target simulation UUID.

        Returns:
            SimulationDetailRead: ``SimulationPlayerDetail`` while ``status != 'completed'``,
                or ``SimulationReviewDetail`` once ``status == 'completed'``.

        Raises:
            ResourceNotFoundError: If ``simulation_id`` does not exist or belongs to another owner.
        """
        simulation = await self._sim_repo.get_simulation(
            session,
            owner_id=owner_id,
            simulation_id=simulation_id,
        )
        if simulation is None:
            raise ResourceNotFoundError(f"Simulation '{simulation_id}' was not found.")

        questions = await self._sim_repo.list_questions(session, simulation_id=simulation.id)
        answers_by_q = await self._sim_repo.list_answers_by_question(
            session,
            simulation_id=simulation.id,
        )
        summary = SimulationSummaryRead.from_orm_simulation(simulation)

        if simulation.status != SimulationStatus.COMPLETED.value:
            player_questions = [
                SimulationQuestionPlayer.from_orm_question(q, answers_by_q.get(q.id))
                for q in questions
            ]
            return SimulationPlayerDetail(
                **summary.model_dump(),
                questions=player_questions,
            )

        citations_by_q = await self._sim_repo.list_citations_by_question(
            session,
            question_ids=[q.id for q in questions],
        )
        review_questions = [
            SimulationQuestionReview.from_orm_question(
                q,
                answers_by_q.get(q.id),
                citations_by_q.get(q.id, []),
            )
            for q in questions
        ]
        return SimulationReviewDetail(
            **summary.model_dump(),
            questions=review_questions,
        )

    async def start_simulation(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        simulation_id: UUID,
    ) -> SimulationSummaryRead:
        """Transition a simulation from ``ready`` to ``in_progress`` and stamp ``started_at``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            simulation_id (UUID): Target simulation UUID.

        Returns:
            SimulationSummaryRead: Updated simulation in ``in_progress`` status.

        Raises:
            ResourceNotFoundError: If the simulation is not found for ``owner_id``.
            InvalidStateTransitionError: If ``status != 'ready'`` (e.g., still ``generating``
                or already ``in_progress``/``completed``).
        """
        simulation = await self._sim_repo.get_simulation(
            session,
            owner_id=owner_id,
            simulation_id=simulation_id,
            for_update=True,
        )
        if simulation is None:
            raise ResourceNotFoundError(f"Simulation '{simulation_id}' was not found.")

        if simulation.status != SimulationStatus.READY.value:
            raise InvalidStateTransitionError(
                f"Cannot start simulation in status '{simulation.status}'; expected 'ready'."
            )

        now = utc_now()
        simulation.status = SimulationStatus.IN_PROGRESS.value
        simulation.started_at = now
        simulation.updated_at = now
        await session.flush()
        await session.commit()
        return SimulationSummaryRead.from_orm_simulation(simulation)

    async def save_answer(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        simulation_id: UUID,
        question_id: UUID,
        data: SimulationAnswerPut,
    ) -> SimulationAnswerRead:
        """Idempotently save or update a student answer draft while ``status == 'in_progress'``.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            simulation_id (UUID): Target simulation UUID.
            question_id (UUID): Target question UUID inside ``simulation_id``.
            data (SimulationAnswerPut): Selected answer and review flag.

        Returns:
            SimulationAnswerRead: Persisted answer state.

        Raises:
            ResourceNotFoundError: If simulation or question is not found for ``owner_id``.
            InvalidStateTransitionError: If ``status != 'in_progress'`` or answer choice is
                incompatible with the simulation's format/options count.
        """
        simulation = await self._sim_repo.get_simulation(
            session,
            owner_id=owner_id,
            simulation_id=simulation_id,
        )
        if simulation is None:
            raise ResourceNotFoundError(f"Simulation '{simulation_id}' was not found.")

        if simulation.status != SimulationStatus.IN_PROGRESS.value:
            raise InvalidStateTransitionError(
                f"Cannot modify answers while simulation status is '{simulation.status}'; "
                "answers are mutable only in 'in_progress' status."
            )

        question = await self._sim_repo.get_question(
            session,
            simulation_id=simulation.id,
            question_id=question_id,
        )
        if question is None:
            raise ResourceNotFoundError(
                f"Question '{question_id}' was not found in simulation '{simulation_id}'."
            )

        selected = data.selected_answer
        if selected is not None:
            if simulation.question_format == "multiple_choice":
                allowed = {chr(ord("A") + i) for i in range(simulation.options_count)}
                if selected not in allowed:
                    raise InvalidStateTransitionError(
                        f"Answer '{selected}' is invalid for a {simulation.options_count}-option "
                        "multiple-choice simulation."
                    )
            elif selected not in {"TRUE", "FALSE"}:
                raise InvalidStateTransitionError(
                    f"Answer '{selected}' is invalid for a true_false simulation; "
                    "expected 'TRUE' or 'FALSE'."
                )

        answer = await self._sim_repo.upsert_answer(
            session,
            simulation_id=simulation.id,
            question_id=question.id,
            selected_answer=selected,
            flagged_for_review=data.flagged_for_review,
        )
        await session.commit()
        return SimulationAnswerRead.from_orm_answer(answer)

    async def submit_simulation(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        simulation_id: UUID,
    ) -> SimulationReviewDetail:
        """Finalize a simulation (``in_progress -> completed``), grade answers, and lock it.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            simulation_id (UUID): Target simulation UUID.

        Returns:
            SimulationReviewDetail: Complete graded review payload with verifiable scholia.

        Raises:
            ResourceNotFoundError: If ``simulation_id`` does not exist for ``owner_id``.
            InvalidStateTransitionError: If ``status != 'in_progress'`` or blank answers exist
                when ``allow_blank`` is ``False``.
        """
        simulation = await self._sim_repo.get_simulation(
            session,
            owner_id=owner_id,
            simulation_id=simulation_id,
            for_update=True,
        )
        if simulation is None:
            raise ResourceNotFoundError(f"Simulation '{simulation_id}' was not found.")

        if simulation.status != SimulationStatus.IN_PROGRESS.value:
            raise InvalidStateTransitionError(
                f"Cannot submit simulation in status '{simulation.status}'; expected 'in_progress'."
            )

        questions = await self._sim_repo.list_questions(session, simulation_id=simulation.id)
        answers_by_q = await self._sim_repo.list_answers_by_question(
            session,
            simulation_id=simulation.id,
        )

        if not simulation.allow_blank:
            unanswered = [
                q.order_index + 1
                for q in questions
                if (answers_by_q.get(q.id) is None or answers_by_q[q.id].selected_answer is None)
            ]
            if unanswered:
                raise InvalidStateTransitionError(
                    "Blank answers are disabled for this simulation; answer all questions first.",
                    meta={"unanswered_question_numbers": unanswered},
                )

        score_inputs = [
            QuestionAnswerInput(
                question_id=q.id,
                correct_answer=q.correct_answer,
                selected_answer=(
                    answers_by_q[q.id].selected_answer if q.id in answers_by_q else None
                ),
            )
            for q in questions
        ]
        score_fmt: ScoreFormat = (
            "true_false" if simulation.question_format == "true_false" else "multiple_choice"
        )
        result = score_simulation(
            score_inputs,
            question_format=score_fmt,
            wrong_answer_penalty=simulation.wrong_answer_penalty,
        )

        persisted_answers = {}
        for graded in result.graded_questions:
            existing = answers_by_q.get(graded.question_id)
            flagged = existing.flagged_for_review if existing is not None else False
            persisted_answers[graded.question_id] = await self._sim_repo.upsert_answer(
                session,
                simulation_id=simulation.id,
                question_id=graded.question_id,
                selected_answer=graded.selected_answer,
                flagged_for_review=flagged,
                is_correct=graded.is_correct,
                score_delta=graded.score_delta,
            )

        now = utc_now()
        elapsed = (
            max(0, int((now - simulation.started_at).total_seconds()))
            if simulation.started_at is not None
            else 0
        )
        simulation.status = SimulationStatus.COMPLETED.value
        simulation.submitted_at = now
        simulation.elapsed_seconds = elapsed
        simulation.correct_count = result.correct_count
        simulation.wrong_count = result.wrong_count
        simulation.blank_count = result.blank_count
        simulation.raw_score = result.raw_score
        simulation.net_score = result.net_score
        simulation.percentage = result.percentage
        simulation.updated_at = now
        await session.flush()

        citations_by_q = await self._sim_repo.list_citations_by_question(
            session,
            question_ids=[q.id for q in questions],
        )
        await session.commit()

        summary = SimulationSummaryRead.from_orm_simulation(simulation)
        review_questions = [
            SimulationQuestionReview.from_orm_question(
                q,
                persisted_answers.get(q.id),
                citations_by_q.get(q.id, []),
            )
            for q in questions
        ]
        return SimulationReviewDetail(
            **summary.model_dump(),
            questions=review_questions,
        )

    async def delete_simulation(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        simulation_id: UUID,
    ) -> None:
        """Delete an owner-scoped simulation and all its questions, citations, and answers.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            simulation_id (UUID): Target simulation UUID.

        Raises:
            ResourceNotFoundError: If ``simulation_id`` does not exist for ``owner_id``.
        """
        simulation = await self._sim_repo.get_simulation(
            session,
            owner_id=owner_id,
            simulation_id=simulation_id,
        )
        if simulation is None:
            raise ResourceNotFoundError(f"Simulation '{simulation_id}' was not found.")

        await self._sim_repo.delete_simulation(session, simulation=simulation)
        await session.commit()
