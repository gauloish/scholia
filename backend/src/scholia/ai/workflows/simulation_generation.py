"""Deterministic simulation generation workflow orchestrating RAG, generator, validator, and critic.

Implements Sections 1, 2.3-2.4, and 3 of ``docs/specs/06-agentic-architecture-and-llm-ops.md``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.ai.agents.critic import (
    QUESTION_CRITIC_PROMPT_VERSION,
    QUESTION_CRITIC_ROLE,
    QuestionCriticAgent,
    format_critic_feedback,
    is_verdict_approved,
)
from scholia.ai.agents.generator import (
    QUESTION_GENERATOR_PROMPT_VERSION,
    QUESTION_GENERATOR_ROLE,
    BibliographyChunkContext,
    FewShotExampleContext,
    GeneratedQuestionDraft,
    QuestionGenerationInput,
    QuestionGeneratorAgent,
)
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.llm.protocol import LLMGateway
from scholia.ai.llm.traces import AgentTraceRecord, AgentTraceRepository
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.ai.workflows.validator import ProgrammaticQuestionValidator
from scholia.core.errors import BudgetExceededError
from scholia.db.base import TraceStatus
from scholia.db.models.document import DocumentChunk, PastQuestion
from scholia.modules.jobs.errors import JobExecutionError

DifficultySetting = Literal["easy", "medium", "hard", "mixed"]
ConcreteDifficulty = Literal["easy", "medium", "hard"]
QuestionFormatType = Literal["multiple_choice", "true_false"]

GLOBAL_GENERATOR_CALL_MULTIPLIER = 4
DEFAULT_MAX_REFINEMENT_ROUNDS = 2
DEFAULT_BIBLIOGRAPHY_FINAL_CHUNKS = 6
DEFAULT_FEW_SHOT_LIMIT = 3


@dataclass(frozen=True, slots=True)
class TopicSlotSpec:
    """Eligible syllabus topic metadata used to schedule balanced generation slots.

    Attributes:
        topic_id (UUID): Canonical ``syllabus_topics.id``.
        topic_title (str): Human-readable title snapshotted onto ``simulation_questions``.
        topic_path (str): Full hierarchical path (``Discipline > Topic > Subtopic``).
        descendant_topic_ids (list[UUID]): Child/descendant topic IDs for RAG subtree expansion.
    """

    topic_id: UUID
    topic_title: str
    topic_path: str
    descendant_topic_ids: list[UUID] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class QuestionSlotPlan:
    """Single scheduled question slot pairing order index, syllabus topic, and difficulty.

    Attributes:
        order_index (int): Zero-based question order inside the target simulation.
        topic (TopicSlotSpec): Assigned syllabus topic specification.
        difficulty (ConcreteDifficulty): Resolved concrete difficulty
            (``easy``/``medium``/``hard``).
    """

    order_index: int
    topic: TopicSlotSpec
    difficulty: ConcreteDifficulty


@dataclass(frozen=True, slots=True)
class SimulationGenerationRequest:
    """Input configuration driving ``SimulationGenerationWorkflow.run``.

    Attributes:
        owner_id (UUID): Tenant owner identifier.
        exam_id (UUID): Owning exam UUID.
        job_id (UUID): Background job UUID used for budget caps and trace persistence.
        target_language (str): BCP 47 target language from ``exam.language``.
        board (str | None): Examination board style (e.g., ``"FGV"``, ``"Cebraspe"``).
        question_format (QuestionFormatType): ``multiple_choice`` or ``true_false``.
        options_count (int): Option count for ``multiple_choice`` (``4`` or ``5``).
        difficulty (DifficultySetting): ``easy``, ``medium``, ``hard``, or ``mixed``.
        requested_question_count (int): Number of questions to generate (``1..50``).
        use_past_exam_style (bool): Whether to retrieve active past questions as few-shots.
        topics (list[TopicSlotSpec]): Non-empty list of eligible syllabus topics.
    """

    owner_id: UUID
    exam_id: UUID
    job_id: UUID
    target_language: str
    board: str | None
    question_format: QuestionFormatType
    options_count: int
    difficulty: DifficultySetting
    requested_question_count: int
    use_past_exam_style: bool
    topics: list[TopicSlotSpec]


@dataclass(frozen=True, slots=True)
class ApprovedQuestionResult:
    """Fully validated and critic-approved question ready for relational persistence.

    Attributes:
        order_index (int): Zero-based position inside the simulation.
        topic_id (UUID): Target syllabus topic UUID.
        topic_title_snapshot (str): Topic title snapshot preserved on ``simulation_questions``.
        draft (GeneratedQuestionDraft): Approved question payload and citations.
        refinement_rounds (int): Total refinement rounds required before approval (``0`` = 1st try).
        chunks_by_id (dict[UUID, BibliographyChunkContext]): Verified chunk provenance map
            enabling immutable ``question_citations`` snapshots in PR-12.
    """

    order_index: int
    topic_id: UUID
    topic_title_snapshot: str
    draft: GeneratedQuestionDraft
    refinement_rounds: int
    chunks_by_id: dict[UUID, BibliographyChunkContext]


@dataclass(frozen=True, slots=True)
class SimulationGenerationResult:
    """Aggregate output returned after all requested simulation questions pass quality gates.

    Attributes:
        questions (list[ApprovedQuestionResult]): Ordered list of ``N`` approved questions.
        total_generator_calls (int): Total invocations made to ``QuestionGeneratorAgent``.
        total_critic_calls (int): Total invocations made to ``QuestionCriticAgent``.
        re_retrieval_fallbacks (int): Number of slots that required fallback re-retrieval.
    """

    questions: list[ApprovedQuestionResult]
    total_generator_calls: int
    total_critic_calls: int
    re_retrieval_fallbacks: int


ChunkLoader = Callable[
    [UUID, Sequence[UUID], dict[UUID, float]],
    Awaitable[dict[UUID, BibliographyChunkContext]],
]
FewShotLoader = Callable[
    [UUID, Sequence[UUID]],
    Awaitable[list[FewShotExampleContext]],
]
TraceRecorder = Callable[[AgentTraceRecord], Awaitable[None]]
CancelChecker = Callable[[], Awaitable[None]]
QuestionApprovedCallback = Callable[[ApprovedQuestionResult, int, int], Awaitable[None]]


def plan_question_slots(
    topics: Sequence[TopicSlotSpec],
    *,
    requested_count: int,
    difficulty: DifficultySetting,
) -> list[QuestionSlotPlan]:
    """Distribute ``requested_count`` question slots across ``topics`` and ``difficulty``.

    Implements Section 3.2 of ``docs/specs/06-agentic-architecture-and-llm-ops.md``:
    - Round-robin topic assignment across all selected eligible topics.
    - When ``difficulty == "mixed"``, balances slots to ``25% easy``, ``50% medium``,
      and ``25% hard`` interleaved deterministically.

    Args:
        topics (Sequence[TopicSlotSpec]): Non-empty ordered list of eligible syllabus topics.
        requested_count (int): Number of questions to plan (must be ``>= 1``).
        difficulty (DifficultySetting): Fixed difficulty or ``"mixed"``.

    Returns:
        list[QuestionSlotPlan]: Ordered slot plan of length ``requested_count``.

    Raises:
        ValueError: If ``topics`` is empty or ``requested_count < 1``.
    """
    if not topics:
        raise ValueError("At least one syllabus topic is required to plan simulation slots.")
    if requested_count < 1:
        raise ValueError(f"requested_count must be >= 1, got {requested_count}.")

    difficulties: list[ConcreteDifficulty]
    if difficulty != "mixed":
        difficulties = [difficulty] * requested_count
    else:
        easy_count = round(requested_count * 0.25)
        hard_count = round(requested_count * 0.25)
        medium_count = requested_count - easy_count - hard_count
        # Deterministic interleaving preserving 25% easy / 50% medium / 25% hard ratios.
        buckets: list[tuple[ConcreteDifficulty, int]] = [
            ("medium", medium_count),
            ("easy", easy_count),
            ("hard", hard_count),
        ]
        difficulties = []
        remaining = {name: count for name, count in buckets}
        cycle: tuple[ConcreteDifficulty, ...] = ("medium", "easy", "medium", "hard")
        cursor = 0
        while len(difficulties) < requested_count:
            candidate = cycle[cursor % len(cycle)]
            cursor += 1
            if remaining[candidate] > 0:
                difficulties.append(candidate)
                remaining[candidate] -= 1
            elif all(v == 0 for v in remaining.values()):  # pragma: no cover
                break

    return [
        QuestionSlotPlan(
            order_index=idx,
            topic=topics[idx % len(topics)],
            difficulty=difficulties[idx],
        )
        for idx in range(requested_count)
    ]


def build_db_chunk_loader(
    session_factory: async_sessionmaker[AsyncSession],
) -> ChunkLoader:
    """Create a PostgreSQL-backed loader verifying active ``document_chunks`` for ``exam_id``.

    Args:
        session_factory (async_sessionmaker[AsyncSession]): Async SQLAlchemy session factory.

    Returns:
        ChunkLoader: Async callable loading verified active chunks keyed by UUID.
    """

    async def _load_chunks(
        exam_id: UUID,
        chunk_ids: Sequence[UUID],
        scores_by_id: dict[UUID, float],
    ) -> dict[UUID, BibliographyChunkContext]:
        if not chunk_ids:
            return {}
        async with session_factory() as session:
            rows = list(
                (
                    await session.scalars(
                        select(DocumentChunk).where(
                            DocumentChunk.exam_id == exam_id,
                            DocumentChunk.id.in_(list(chunk_ids)),
                            DocumentChunk.is_active.is_(True),
                        )
                    )
                ).all()
            )
        return {
            row.id: BibliographyChunkContext(
                chunk_id=row.id,
                content=row.content,
                work_title=row.work_title,
                author=row.author,
                chapter=row.chapter,
                section=row.section,
                page_start=row.page_start,
                page_end=row.page_end,
                rrf_score=scores_by_id.get(row.id, 0.0),
            )
            for row in rows
        }

    return _load_chunks


def build_db_few_shot_loader(
    session_factory: async_sessionmaker[AsyncSession],
) -> FewShotLoader:
    """Create a PostgreSQL-backed loader fetching active past questions for few-shot injection.

    Args:
        session_factory (async_sessionmaker[AsyncSession]): Async SQLAlchemy session factory.

    Returns:
        FewShotLoader: Async callable preserving retrieval rank order of eligible past questions.
    """

    async def _load_few_shots(
        exam_id: UUID,
        question_ids: Sequence[UUID],
    ) -> list[FewShotExampleContext]:
        if not question_ids:
            return []
        async with session_factory() as session:
            rows = list(
                (
                    await session.scalars(
                        select(PastQuestion).where(
                            PastQuestion.exam_id == exam_id,
                            PastQuestion.id.in_(list(question_ids)),
                            PastQuestion.is_active.is_(True),
                            PastQuestion.has_visual_dependency.is_(False),
                        )
                    )
                ).all()
            )
        by_id = {row.id: row for row in rows}
        ordered: list[FewShotExampleContext] = []
        for qid in question_ids:
            row = by_id.get(qid)
            if row is None or not row.correct_answer:
                continue
            ordered.append(
                FewShotExampleContext(
                    question_id=row.id,
                    stem=row.stem,
                    options=list(row.options_json or []),
                    correct_answer=row.correct_answer,
                    board=row.board,
                    exam_year=row.exam_year,
                )
            )
        return ordered

    return _load_few_shots


def build_db_trace_recorder(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    trace_repository: AgentTraceRepository | None = None,
    store_full_prompts: bool = True,
) -> TraceRecorder:
    """Create a PostgreSQL-backed trace recorder persisting ``agent_execution_traces`` rows.

    Args:
        session_factory (async_sessionmaker[AsyncSession]): Async SQLAlchemy session factory.
        trace_repository (AgentTraceRepository | None, optional): Repository override.
            Defaults to a fresh ``AgentTraceRepository()``.
        store_full_prompts (bool, optional): Mirrors ``TRACE_STORE_FULL_PROMPTS``.
            Defaults to ``True``.

    Returns:
        TraceRecorder: Async callable persisting each trace record in an isolated commit.
    """
    repo = trace_repository if trace_repository is not None else AgentTraceRepository()

    async def _record(record: AgentTraceRecord) -> None:
        async with session_factory() as session:
            await repo.record_trace(
                session,
                record=record,
                store_full_prompts=store_full_prompts,
            )
            await session.commit()

    return _record


class SimulationGenerationWorkflow:
    """Deterministic Python workflow coordinating RAG retrieval, generation, validation, and audit.

    Enforces:
    - Budget checks (``LLMGateway.check_budget``) and cooperative cancellation before each call;
    - Zero-token ``ProgrammaticQuestionValidator`` barrier before and after critic audit;
    - Up to ``max_refinement_rounds`` (default ``2``) per chunk set;
    - 1 re-retrieval fallback with ``exclude_point_ids`` when a chunk set fails to yield approval;
    - Global generator call safety cap of ``requested_question_count * 4``;
    - Complete ``agent_execution_traces`` logging for every generator and critic invocation.
    """

    def __init__(
        self,
        *,
        llm_gateway: LLMGateway,
        retriever: HybridRetriever,
        chunk_loader: ChunkLoader,
        few_shot_loader: FewShotLoader | None = None,
        trace_recorder: TraceRecorder | None = None,
        validator: ProgrammaticQuestionValidator | None = None,
        max_refinement_rounds: int = DEFAULT_MAX_REFINEMENT_ROUNDS,
    ) -> None:
        """Initialize the simulation generation workflow.

        Args:
            llm_gateway (LLMGateway): Abstract gateway backing generator, critic, and budget caps.
            retriever (HybridRetriever): Hybrid RAG retriever over Qdrant.
            chunk_loader (ChunkLoader): Loader fetching active PostgreSQL chunks for ``exam_id``.
            few_shot_loader (FewShotLoader | None, optional): Loader fetching active past exam
                questions for stylistic few-shot context. Defaults to ``None`` (no few-shots).
            trace_recorder (TraceRecorder | None, optional): Callback persisting each agent
                execution trace to PostgreSQL. Defaults to ``None`` (no-op in pure unit tests).
            validator (ProgrammaticQuestionValidator | None, optional): Deterministic validator
                override. Defaults to standard ``ProgrammaticQuestionValidator()``.
            max_refinement_rounds (int, optional): Maximum refinement loops per chunk set
                (``0..5``). Defaults to ``2`` (up to 3 generations per retrieval set).
        """
        self._llm = llm_gateway
        self._retriever = retriever
        self._chunk_loader = chunk_loader
        self._few_shot_loader = few_shot_loader
        self._trace_recorder = trace_recorder
        self._validator = validator if validator is not None else ProgrammaticQuestionValidator()
        self._max_refinement_rounds = max(0, max_refinement_rounds)
        self._generator = QuestionGeneratorAgent(llm_gateway)
        self._critic = QuestionCriticAgent(llm_gateway)

    async def _check_budget_or_abort(self, owner_id: UUID, job_id: UUID) -> None:
        """Verify daily and per-job USD caps via ``LLMGateway.check_budget`` prior to dispatch."""
        budget = await self._llm.check_budget(owner_id, job_id)
        if not budget.allowed:
            raise BudgetExceededError(
                f"LLM budget cap exceeded (daily={budget.daily_spent_usd}/{budget.daily_cap_usd}, "
                f"job={budget.job_spent_usd}/{budget.job_cap_usd})."
            )

    async def _record_trace(self, record: AgentTraceRecord) -> None:
        """Persist ``record`` via the configured ``trace_recorder`` when present."""
        if self._trace_recorder is not None:
            await self._trace_recorder(record)

    async def _retrieve_slot_chunks(
        self,
        *,
        request: SimulationGenerationRequest,
        slot: QuestionSlotPlan,
        exclude_chunk_ids: Sequence[UUID],
    ) -> list[BibliographyChunkContext]:
        """Retrieve up to 6 diversified active bibliography chunks verified against PostgreSQL."""
        usage = UsageContext(
            owner_id=request.owner_id,
            exam_id=request.exam_id,
            job_id=request.job_id,
            agent_role="retriever",
        )
        hits = await self._retriever.search_bibliography(
            owner_id=request.owner_id,
            exam_id=request.exam_id,
            query_text=slot.topic.topic_path,
            context=usage,
            topic_ids=[slot.topic.topic_id],
            descendant_topic_ids=slot.topic.descendant_topic_ids,
            final_limit=DEFAULT_BIBLIOGRAPHY_FINAL_CHUNKS,
            exclude_point_ids=exclude_chunk_ids,
        )
        if not hits:
            return []

        scores_by_id = {hit.point_id: hit.score for hit in hits}
        ordered_ids = [hit.point_id for hit in hits]
        loaded_map = await self._chunk_loader(request.exam_id, ordered_ids, scores_by_id)
        return [loaded_map[cid] for cid in ordered_ids if cid in loaded_map]

    async def _retrieve_few_shots(
        self,
        *,
        request: SimulationGenerationRequest,
        slot: QuestionSlotPlan,
    ) -> list[FewShotExampleContext]:
        """Retrieve up to 3 active past-exam few-shot examples when enabled."""
        if not request.use_past_exam_style or self._few_shot_loader is None:
            return []
        usage = UsageContext(
            owner_id=request.owner_id,
            exam_id=request.exam_id,
            job_id=request.job_id,
            agent_role="retriever",
        )
        hits = await self._retriever.search_past_questions(
            owner_id=request.owner_id,
            exam_id=request.exam_id,
            query_text=slot.topic.topic_path,
            context=usage,
            topic_ids=[slot.topic.topic_id],
            limit=DEFAULT_FEW_SHOT_LIMIT,
        )
        if not hits:
            return []
        return await self._few_shot_loader(request.exam_id, [hit.point_id for hit in hits])

    async def run(
        self,
        request: SimulationGenerationRequest,
        *,
        check_cancelled: CancelChecker | None = None,
        on_question_approved: QuestionApprovedCallback | None = None,
    ) -> SimulationGenerationResult:
        """Execute deterministic slot-by-slot generation until all ``N`` questions are approved.

        Args:
            request (SimulationGenerationRequest): Complete simulation generation specification.
            check_cancelled (CancelChecker | None, optional): Cooperative cancellation callback
                invoked before every retrieval and LLM step.
            on_question_approved (QuestionApprovedCallback | None, optional): Optional progress
                hook invoked with ``(approved_question, completed_count, total_count)``.

        Returns:
            SimulationGenerationResult: All ``N`` approved questions and invocation counters.

        Raises:
            BudgetExceededError: If daily or per-job USD spend caps are exceeded.
            JobExecutionError: With non-retryable ``generation_quality_threshold_failed`` if any
                slot fails to pass validation and critic audit within refinement and global caps.
        """
        slots = plan_question_slots(
            request.topics,
            requested_count=request.requested_question_count,
            difficulty=request.difficulty,
        )
        global_generator_cap = request.requested_question_count * GLOBAL_GENERATOR_CALL_MULTIPLIER
        total_generator_calls = 0
        total_critic_calls = 0
        re_retrieval_fallbacks = 0

        approved_questions: list[ApprovedQuestionResult] = []
        approved_stems: list[str] = []

        for slot in slots:
            if check_cancelled is not None:
                await check_cancelled()
            await self._check_budget_or_abort(request.owner_id, request.job_id)

            trace_id = uuid4()
            step_index = 0
            slot_approved: ApprovedQuestionResult | None = None
            excluded_chunk_ids: list[UUID] = []
            few_shots = await self._retrieve_few_shots(request=request, slot=slot)
            few_shot_ids = [str(ex.question_id) for ex in few_shots]

            for retrieval_attempt in (0, 1):
                if retrieval_attempt == 1:
                    re_retrieval_fallbacks += 1
                    logger.info(
                        "Slot {} (topic='{}') exhausting primary chunks; triggering re-retrieval.",
                        slot.order_index,
                        slot.topic.topic_title,
                    )

                chunks = await self._retrieve_slot_chunks(
                    request=request,
                    slot=slot,
                    exclude_chunk_ids=excluded_chunk_ids,
                )
                if not chunks:
                    if retrieval_attempt == 0:
                        raise JobExecutionError(
                            "generation_quality_threshold_failed",
                            (
                                f"No active bibliographic chunks could be retrieved for topic "
                                f"'{slot.topic.topic_title}' ({slot.topic.topic_id})."
                            ),
                            retryable=False,
                        )
                    break

                chunks_by_id = {c.chunk_id: c for c in chunks}
                active_db_chunk_ids = set(chunks_by_id.keys())
                retrieved_chunks_trace = [c.to_trace_dict() for c in chunks]
                refinement_feedback: list[str] = []

                for round_idx in range(self._max_refinement_rounds + 1):
                    if check_cancelled is not None:
                        await check_cancelled()
                    await self._check_budget_or_abort(request.owner_id, request.job_id)

                    if total_generator_calls >= global_generator_cap:
                        raise JobExecutionError(
                            "generation_quality_threshold_failed",
                            (
                                f"Reached global generator call limit ({global_generator_cap}) "
                                f"before approving all {request.requested_question_count} "
                                "grounded questions."
                            ),
                            retryable=False,
                        )

                    gen_context = UsageContext(
                        owner_id=request.owner_id,
                        exam_id=request.exam_id,
                        job_id=request.job_id,
                        agent_role=QUESTION_GENERATOR_ROLE,
                        prompt_version=QUESTION_GENERATOR_PROMPT_VERSION,
                    )
                    gen_input = QuestionGenerationInput(
                        target_language=request.target_language,
                        board=request.board,
                        question_format=request.question_format,
                        options_count=request.options_count,
                        difficulty=slot.difficulty,
                        topic_path=slot.topic.topic_path,
                        chunks=chunks,
                        few_shot_examples=few_shots,
                        previous_stems=approved_stems,
                        refinement_feedback=refinement_feedback,
                    )

                    gen_response, gen_messages = await self._generator.generate(
                        gen_input,
                        context=gen_context,
                    )
                    total_generator_calls += 1
                    draft = gen_response.data

                    # Pre-critic deterministic programmatic validation (0 tokens)
                    pre_validation = self._validator.validate(
                        draft,
                        expected_format=request.question_format,
                        expected_options_count=request.options_count,
                        retrieved_chunks_by_id=chunks_by_id,
                        active_exam_chunk_ids=active_db_chunk_ids,
                        existing_stems=approved_stems,
                    )
                    await self._record_trace(
                        AgentTraceRecord(
                            owner_id=request.owner_id,
                            exam_id=request.exam_id,
                            job_id=request.job_id,
                            trace_id=trace_id,
                            step_index=step_index,
                            agent_role=QUESTION_GENERATOR_ROLE,
                            prompt_version=QUESTION_GENERATOR_PROMPT_VERSION,
                            model=gen_response.model_used,
                            latency_ms=gen_response.latency_ms,
                            status=(
                                TraceStatus.SUCCESS
                                if pre_validation.valid
                                else TraceStatus.REJECTED
                            ),
                            retrieved_chunks_json=retrieved_chunks_trace,
                            few_shot_question_ids=few_shot_ids,
                            structured_output_json=draft.model_dump(mode="json"),
                            raw_prompt_messages=gen_messages,
                            error_message=(
                                None
                                if pre_validation.valid
                                else "; ".join(pre_validation.to_feedback_messages())
                            ),
                        )
                    )
                    step_index += 1

                    if not pre_validation.valid:
                        # Return programmatic defects immediately without spending a critic call.
                        refinement_feedback = pre_validation.to_feedback_messages()
                        continue

                    if check_cancelled is not None:
                        await check_cancelled()
                    await self._check_budget_or_abort(request.owner_id, request.job_id)

                    critic_context = UsageContext(
                        owner_id=request.owner_id,
                        exam_id=request.exam_id,
                        job_id=request.job_id,
                        agent_role=QUESTION_CRITIC_ROLE,
                        prompt_version=QUESTION_CRITIC_PROMPT_VERSION,
                    )
                    critic_response, critic_messages = await self._critic.audit(
                        draft=draft,
                        topic_path=slot.topic.topic_path,
                        target_language=request.target_language,
                        difficulty=slot.difficulty,
                        chunks=chunks,
                        context=critic_context,
                    )
                    total_critic_calls += 1
                    verdict = critic_response.data
                    critic_ok = is_verdict_approved(verdict)

                    await self._record_trace(
                        AgentTraceRecord(
                            owner_id=request.owner_id,
                            exam_id=request.exam_id,
                            job_id=request.job_id,
                            trace_id=trace_id,
                            step_index=step_index,
                            agent_role=QUESTION_CRITIC_ROLE,
                            prompt_version=QUESTION_CRITIC_PROMPT_VERSION,
                            model=critic_response.model_used,
                            latency_ms=critic_response.latency_ms,
                            status=TraceStatus.SUCCESS if critic_ok else TraceStatus.REJECTED,
                            retrieved_chunks_json=retrieved_chunks_trace,
                            few_shot_question_ids=few_shot_ids,
                            critic_verdict_json=verdict.model_dump(mode="json"),
                            raw_prompt_messages=critic_messages,
                        )
                    )
                    step_index += 1

                    if not critic_ok:
                        refinement_feedback = format_critic_feedback(verdict)
                        continue

                    # Post-critic programmatic sanity check (0 tokens, per 06 §3.1)
                    post_validation = self._validator.validate(
                        draft,
                        expected_format=request.question_format,
                        expected_options_count=request.options_count,
                        retrieved_chunks_by_id=chunks_by_id,
                        active_exam_chunk_ids=active_db_chunk_ids,
                        existing_stems=approved_stems,
                    )
                    if not post_validation.valid:  # pragma: no cover - defensive double check
                        refinement_feedback = post_validation.to_feedback_messages()
                        continue

                    total_rounds_used = (
                        retrieval_attempt * (self._max_refinement_rounds + 1) + round_idx
                    )
                    slot_approved = ApprovedQuestionResult(
                        order_index=slot.order_index,
                        topic_id=slot.topic.topic_id,
                        topic_title_snapshot=slot.topic.topic_title,
                        draft=draft,
                        refinement_rounds=total_rounds_used,
                        chunks_by_id=chunks_by_id,
                    )
                    break

                if slot_approved is not None:
                    break

                excluded_chunk_ids.extend(chunks_by_id.keys())

            if slot_approved is None:
                raise JobExecutionError(
                    "generation_quality_threshold_failed",
                    (
                        f"Failed to generate a grounded, critic-approved question for slot "
                        f"{slot.order_index + 1} (topic='{slot.topic.topic_title}') after "
                        f"refinement rounds and re-retrieval fallback."
                    ),
                    retryable=False,
                )

            approved_questions.append(slot_approved)
            approved_stems.append(slot_approved.draft.stem)

            if on_question_approved is not None:
                await on_question_approved(
                    slot_approved,
                    len(approved_questions),
                    request.requested_question_count,
                )

        return SimulationGenerationResult(
            questions=approved_questions,
            total_generator_calls=total_generator_calls,
            total_critic_calls=total_critic_calls,
            re_retrieval_fallbacks=re_retrieval_fallbacks,
        )
