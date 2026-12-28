"""PostgreSQL repository for simulations, subtree pre-validation, answers, and scholia."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from scholia.db.base import SimulationStatus, utc_now
from scholia.db.models.document import ChunkTopic, DocumentChunk
from scholia.db.models.exam import SyllabusTopic
from scholia.db.models.simulation import (
    QuestionCitation,
    Simulation,
    SimulationAnswer,
    SimulationQuestion,
)


class SimulationRepository:
    """SQLAlchemy repository for ``simulations``, questions, citations, and answers."""

    async def validate_topic_bibliography_coverage(
        self,
        session: AsyncSession,
        *,
        exam_id: UUID,
        topic_ids: Sequence[UUID],
    ) -> tuple[list[UUID], list[UUID]]:
        """Check syllabus existence and active bibliographic coverage across topic subtrees.

        A selected topic ``T`` is considered covered if ``T`` itself OR any descendant node
        in ``T``'s syllabus subtree is linked to at least one active ``DocumentChunk``
        (``RF-09`` / ``RNF-02``).

        Args:
            session (AsyncSession): Active database session.
            exam_id (UUID): Owning exam UUID.
            topic_ids (Sequence[UUID]): Deduplicated selected syllabus topic UUIDs.

        Returns:
            tuple[list[UUID], list[UUID]]: Pair ``(missing_topic_ids, uncovered_topic_ids)``
                preserving input ordering.
        """
        ordered_unique = list(dict.fromkeys(topic_ids))
        if not ordered_unique:
            return [], []

        all_topics = list(
            (
                await session.scalars(select(SyllabusTopic).where(SyllabusTopic.exam_id == exam_id))
            ).all()
        )
        known_ids = {t.id for t in all_topics}
        missing = [tid for tid in ordered_unique if tid not in known_ids]
        if missing:
            return missing, []

        children_by_parent: dict[UUID | None, list[UUID]] = defaultdict(list)
        for node in all_topics:
            children_by_parent[node.parent_id].append(node.id)

        covered_direct_topics = set(
            (
                await session.scalars(
                    select(ChunkTopic.topic_id)
                    .join(DocumentChunk, ChunkTopic.chunk_id == DocumentChunk.id)
                    .where(
                        DocumentChunk.exam_id == exam_id,
                        DocumentChunk.is_active.is_(True),
                    )
                    .distinct()
                )
            ).all()
        )

        uncovered: list[UUID] = []
        for target_tid in ordered_unique:
            # BFS over the selected topic's subtree checking for any active linked chunk.
            queue: deque[UUID] = deque([target_tid])
            visited: set[UUID] = set()
            has_coverage = False
            while queue:
                current = queue.popleft()
                if current in visited:
                    continue
                visited.add(current)
                if current in covered_direct_topics:
                    has_coverage = True
                    break
                queue.extend(children_by_parent.get(current, []))
            if not has_coverage:
                uncovered.append(target_tid)

        return [], uncovered

    async def list_simulations(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Simulation], int]:
        """List owner-scoped simulations for ``exam_id`` ordered newest-first.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            exam_id (UUID): Owning exam UUID.
            page (int, optional): 1-based page index. Defaults to ``1``.
            page_size (int, optional): Items per page. Defaults to ``20``.

        Returns:
            tuple[list[Simulation], int]: Page of simulation rows and total count.
        """
        conditions = (
            Simulation.owner_id == owner_id,
            Simulation.exam_id == exam_id,
        )
        total = int(await session.scalar(select(func.count(Simulation.id)).where(*conditions)) or 0)
        offset = (page - 1) * page_size
        items = list(
            (
                await session.scalars(
                    select(Simulation)
                    .where(*conditions)
                    .order_by(Simulation.created_at.desc(), Simulation.id.desc())
                    .offset(offset)
                    .limit(page_size)
                )
            ).all()
        )
        return items, total

    async def create_simulation(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        exam_id: UUID,
        job_id: UUID | None,
        title: str,
        question_format: str,
        options_count: int,
        wrong_answer_penalty: Decimal,
        allow_blank: bool,
        requested_question_count: int,
        difficulty: str,
        use_past_exam_style: bool,
        selected_topic_ids: Sequence[UUID],
        time_limit_minutes: int | None,
    ) -> Simulation:
        """Insert and flush a new ``Simulation`` row in ``generating`` status.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Tenant owner identifier.
            exam_id (UUID): Owning exam UUID.
            job_id (UUID | None): Associated ``generate_simulation`` job UUID.
            title (str): Simulation title.
            question_format (str): ``multiple_choice`` or ``true_false``.
            options_count (int): Option count snapshot (``4`` or ``5``).
            wrong_answer_penalty (Decimal): Penalty snapshot for wrong ``true_false`` answers.
            allow_blank (bool): Blank-answer policy snapshot.
            requested_question_count (int): Configured question count (``1..50``).
            difficulty (str): Configured difficulty mode.
            use_past_exam_style (bool): Whether past-exam few-shot style is enabled.
            selected_topic_ids (Sequence[UUID]): Selected syllabus topic UUIDs.
            time_limit_minutes (int | None): Optional timer limit in minutes.

        Returns:
            Simulation: Newly flushed ``Simulation`` ORM instance.
        """
        sim = Simulation(
            owner_id=owner_id,
            exam_id=exam_id,
            job_id=job_id,
            title=title.strip(),
            status=SimulationStatus.GENERATING.value,
            question_format=question_format,
            options_count=options_count,
            wrong_answer_penalty=wrong_answer_penalty,
            allow_blank=allow_blank,
            requested_question_count=requested_question_count,
            difficulty=difficulty,
            use_past_exam_style=use_past_exam_style,
            selected_topic_ids=[str(tid) for tid in dict.fromkeys(selected_topic_ids)],
            time_limit_minutes=time_limit_minutes,
        )
        session.add(sim)
        await session.flush()
        return sim

    async def get_simulation(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        simulation_id: UUID,
        for_update: bool = False,
    ) -> Simulation | None:
        """Fetch a single owner-scoped ``Simulation`` row by UUID.

        Args:
            session (AsyncSession): Active database session.
            owner_id (UUID): Authenticated/local owner identifier.
            simulation_id (UUID): Target simulation UUID.
            for_update (bool, optional): Acquire row lock for atomic state transitions.
                Defaults to ``False``.

        Returns:
            Simulation | None: Matching simulation row, or ``None``.
        """
        stmt = select(Simulation).where(
            Simulation.id == simulation_id,
            Simulation.owner_id == owner_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return await session.scalar(stmt)

    async def list_questions(
        self,
        session: AsyncSession,
        *,
        simulation_id: UUID,
    ) -> list[SimulationQuestion]:
        """Load all generated questions for ``simulation_id`` ordered by ``order_index``."""
        return list(
            (
                await session.scalars(
                    select(SimulationQuestion)
                    .where(SimulationQuestion.simulation_id == simulation_id)
                    .order_by(SimulationQuestion.order_index.asc())
                )
            ).all()
        )

    async def get_question(
        self,
        session: AsyncSession,
        *,
        simulation_id: UUID,
        question_id: UUID,
    ) -> SimulationQuestion | None:
        """Fetch a single ``SimulationQuestion`` belonging to ``simulation_id``."""
        return await session.scalar(
            select(SimulationQuestion).where(
                SimulationQuestion.id == question_id,
                SimulationQuestion.simulation_id == simulation_id,
            )
        )

    async def list_citations_by_question(
        self,
        session: AsyncSession,
        *,
        question_ids: Sequence[UUID],
    ) -> dict[UUID, list[QuestionCitation]]:
        """Load verifiable citations grouped by ``simulation_question_id``."""
        if not question_ids:
            return {}
        rows = list(
            (
                await session.scalars(
                    select(QuestionCitation)
                    .where(QuestionCitation.simulation_question_id.in_(list(question_ids)))
                    .order_by(QuestionCitation.created_at.asc(), QuestionCitation.id.asc())
                )
            ).all()
        )
        grouped: dict[UUID, list[QuestionCitation]] = defaultdict(list)
        for row in rows:
            grouped[row.simulation_question_id].append(row)
        return dict(grouped)

    async def list_answers_by_question(
        self,
        session: AsyncSession,
        *,
        simulation_id: UUID,
    ) -> dict[UUID, SimulationAnswer]:
        """Load student answers keyed by ``simulation_question_id`` for ``simulation_id``."""
        rows = list(
            (
                await session.scalars(
                    select(SimulationAnswer).where(SimulationAnswer.simulation_id == simulation_id)
                )
            ).all()
        )
        return {row.simulation_question_id: row for row in rows}

    async def upsert_answer(
        self,
        session: AsyncSession,
        *,
        simulation_id: UUID,
        question_id: UUID,
        selected_answer: str | None,
        flagged_for_review: bool,
        is_correct: bool | None = None,
        score_delta: Decimal | None = None,
    ) -> SimulationAnswer:
        """Idempotently create or update a ``SimulationAnswer`` via ``ON CONFLICT DO UPDATE``.

        Args:
            session (AsyncSession): Active database session.
            simulation_id (UUID): Owning simulation UUID.
            question_id (UUID): Target simulation question UUID.
            selected_answer (str | None): Selected option or ``None``.
            flagged_for_review (bool): Review flag toggle.
            is_correct (bool | None, optional): Grading outcome (set on submit).
            score_delta (Decimal | None, optional): Point delta (set on submit).

        Returns:
            SimulationAnswer: Persisted answer row.
        """
        now = utc_now()
        update_values: dict[str, object] = {
            "selected_answer": selected_answer,
            "flagged_for_review": flagged_for_review,
            "answered_at": now,
        }
        if is_correct is not None or score_delta is not None:
            update_values["is_correct"] = is_correct
            update_values["score_delta"] = score_delta

        stmt = (
            pg_insert(SimulationAnswer)
            .values(
                simulation_id=simulation_id,
                simulation_question_id=question_id,
                selected_answer=selected_answer,
                flagged_for_review=flagged_for_review,
                is_correct=is_correct,
                score_delta=score_delta,
                answered_at=now,
            )
            .on_conflict_do_update(
                constraint="uq_simulation_answers_sim_question",
                set_=update_values,
            )
        )
        await session.execute(stmt)
        await session.flush()
        row = await session.scalar(
            select(SimulationAnswer).where(
                SimulationAnswer.simulation_id == simulation_id,
                SimulationAnswer.simulation_question_id == question_id,
            )
        )
        if row is None:  # pragma: no cover - guarded by upsert above
            raise RuntimeError(f"Failed to load SimulationAnswer for question '{question_id}'.")
        return row

    async def delete_simulation(
        self,
        session: AsyncSession,
        *,
        simulation: Simulation,
    ) -> None:
        """Delete a simulation row, cascading questions, citations, and answers."""
        await session.delete(simulation)
        await session.flush()
