"""Async worker job handler for ``generate_simulation`` persisting questions and scholia snapshots.

Connects ``SimulationGenerationWorkflow`` (PR-11) to the PostgreSQL ``SKIP LOCKED`` worker
and enforces the database-level ``question_citations`` trigger (``RNF-02``).
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scholia.ai.embeddings.protocol import EmbeddingService
from scholia.ai.llm.protocol import LLMGateway
from scholia.ai.llm.traces import AgentTraceRepository
from scholia.ai.retrieval.protocol import VectorStore
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.ai.workflows.simulation_generation import (
    ApprovedQuestionResult,
    DifficultySetting,
    QuestionFormatType,
    SimulationGenerationRequest,
    SimulationGenerationWorkflow,
    TopicSlotSpec,
    build_db_chunk_loader,
    build_db_few_shot_loader,
    build_db_trace_recorder,
)
from scholia.db.base import SimulationStatus, utc_now
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.models.simulation import (
    QuestionCitation,
    Simulation,
    SimulationQuestion,
)
from scholia.modules.ingestion.pipelines.common import build_topic_path_map
from scholia.modules.jobs.errors import JobCancelledError, JobExecutionError
from scholia.modules.jobs.runner import JobContext, JobHandler


def _collect_descendants(
    root_id: UUID,
    children_by_parent: dict[UUID | None, list[UUID]],
) -> list[UUID]:
    """Collect all descendant topic UUIDs strictly beneath ``root_id`` via BFS."""
    descendants: list[UUID] = []
    queue: deque[UUID] = deque(children_by_parent.get(root_id, []))
    visited: set[UUID] = {root_id}
    while queue:
        current = queue.popleft()
        if current in visited:
            continue
        visited.add(current)
        descendants.append(current)
        queue.extend(children_by_parent.get(current, []))
    return descendants


async def _mark_simulation_failed(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    simulation_id: UUID,
) -> None:
    """Mark ``simulations.status = 'failed'`` in an isolated transaction without partial items."""
    async with session_factory() as session:
        sim = await session.get(Simulation, simulation_id)
        if sim is None:
            return
        await session.execute(
            delete(SimulationQuestion).where(SimulationQuestion.simulation_id == simulation_id)
        )
        sim.status = SimulationStatus.FAILED.value
        sim.updated_at = utc_now()
        await session.commit()


def build_generate_simulation_handler(
    *,
    vector_store: VectorStore,
    embedding_service: EmbeddingService,
    llm_gateway: LLMGateway,
    trace_repository: AgentTraceRepository | None = None,
) -> JobHandler:
    """Create the ``generate_simulation`` worker handler bound to abstract AI/vector protocols.

    Args:
        vector_store (VectorStore): Hybrid Qdrant vector store boundary.
        embedding_service (EmbeddingService): Dense embedding provider for hybrid retrieval.
        llm_gateway (LLMGateway): LLM gateway backing generator, critic, and budget checks.
        trace_repository (AgentTraceRepository | None, optional): Optional trace repository.
            Defaults to a fresh ``AgentTraceRepository()``.

    Returns:
        JobHandler: Async handler processing ``JobType.GENERATE_SIMULATION`` jobs.
    """
    trace_repo = trace_repository if trace_repository is not None else AgentTraceRepository()
    retriever = HybridRetriever(
        vector_store=vector_store,
        embedding_service=embedding_service,
    )

    async def handle_generate_simulation(ctx: JobContext) -> dict[str, Any]:
        """Run ``SimulationGenerationWorkflow`` and persist questions + citation snapshots."""
        raw_sim_id = ctx.job.payload_json.get("simulation_id")
        if not raw_sim_id:
            raise JobExecutionError(
                "invalid_job_payload",
                f"Job '{ctx.job.id}' is missing required 'simulation_id' in payload_json.",
                retryable=False,
            )
        try:
            simulation_id = UUID(str(raw_sim_id))
        except ValueError as exc:
            raise JobExecutionError(
                "invalid_job_payload",
                f"Job '{ctx.job.id}' has invalid 'simulation_id' UUID '{raw_sim_id}'.",
                retryable=False,
            ) from exc

        await ctx.check_cancelled()

        async with ctx.session_factory() as session:
            simulation = await session.scalar(
                select(Simulation).where(
                    Simulation.id == simulation_id,
                    Simulation.owner_id == ctx.job.owner_id,
                )
            )
            if simulation is None:
                raise JobExecutionError(
                    "simulation_not_found",
                    f"Simulation '{simulation_id}' was not found for owner '{ctx.job.owner_id}'.",
                    retryable=False,
                )
            exam = await session.get(Exam, simulation.exam_id)
            if exam is None:
                raise JobExecutionError(
                    "exam_not_found",
                    f"Owning exam '{simulation.exam_id}' was not found.",
                    retryable=False,
                )

            all_topics = list(
                (
                    await session.scalars(
                        select(SyllabusTopic)
                        .where(SyllabusTopic.exam_id == exam.id)
                        .order_by(SyllabusTopic.depth.asc(), SyllabusTopic.order_index.asc())
                    )
                ).all()
            )
            topic_by_id = {t.id: t for t in all_topics}
            path_map = build_topic_path_map(all_topics)
            children_by_parent: dict[UUID | None, list[UUID]] = defaultdict(list)
            for node in all_topics:
                children_by_parent[node.parent_id].append(node.id)

            topic_specs: list[TopicSlotSpec] = []
            for raw_tid in simulation.selected_topic_ids or []:
                tid = UUID(str(raw_tid))
                selected_topic = topic_by_id.get(tid)
                if selected_topic is None:
                    continue
                topic_specs.append(
                    TopicSlotSpec(
                        topic_id=selected_topic.id,
                        topic_title=selected_topic.title,
                        topic_path=path_map[selected_topic.id],
                        descendant_topic_ids=_collect_descendants(
                            selected_topic.id, children_by_parent
                        ),
                    )
                )

            if not topic_specs:
                raise JobExecutionError(
                    "insufficient_bibliography",
                    "No valid syllabus topics remain for this simulation.",
                    retryable=False,
                )

            q_format: QuestionFormatType = (
                "true_false" if simulation.question_format == "true_false" else "multiple_choice"
            )
            diff: DifficultySetting = (
                simulation.difficulty  # type: ignore[assignment]
            )
            gen_request = SimulationGenerationRequest(
                owner_id=ctx.job.owner_id,
                exam_id=exam.id,
                job_id=ctx.job.id,
                target_language=exam.language,
                board=exam.board,
                question_format=q_format,
                options_count=simulation.options_count,
                difficulty=diff,
                requested_question_count=simulation.requested_question_count,
                use_past_exam_style=simulation.use_past_exam_style,
                topics=topic_specs,
            )

        workflow = SimulationGenerationWorkflow(
            llm_gateway=llm_gateway,
            retriever=retriever,
            chunk_loader=build_db_chunk_loader(ctx.session_factory),
            few_shot_loader=build_db_few_shot_loader(ctx.session_factory),
            trace_recorder=build_db_trace_recorder(
                ctx.session_factory,
                trace_repository=trace_repo,
                store_full_prompts=ctx.settings.trace_store_full_prompts,
            ),
            max_refinement_rounds=ctx.settings.max_refinement_rounds,
        )

        async def _report_slot_progress(
            _approved: ApprovedQuestionResult,
            completed: int,
            total: int,
        ) -> None:
            await ctx.report_progress(
                current=completed,
                total=total,
                stage_code="generating_questions",
                stage_message=f"Gerada e auditada questão {completed} de {total}.",
            )

        try:
            await ctx.report_progress(
                current=0,
                total=gen_request.requested_question_count,
                stage_code="generating_questions",
                stage_message=(
                    f"Iniciando geração agêntica de {gen_request.requested_question_count} "
                    "questões fundamentadas."
                ),
            )
            result = await workflow.run(
                gen_request,
                check_cancelled=ctx.check_cancelled,
                on_question_approved=_report_slot_progress,
            )

            await ctx.check_cancelled()

            # Persist all approved questions + immutable citation snapshots in one atomic commit.
            async with ctx.session_factory() as session:
                sim_row = await session.get(Simulation, simulation_id)
                if sim_row is None:
                    raise JobExecutionError(
                        "simulation_not_found",
                        f"Simulation '{simulation_id}' was deleted during generation.",
                        retryable=False,
                    )

                await session.execute(
                    delete(SimulationQuestion).where(
                        SimulationQuestion.simulation_id == simulation_id
                    )
                )
                await session.flush()

                total_citations = 0
                for approved in result.questions:
                    q_id = uuid4()
                    q_row = SimulationQuestion(
                        id=q_id,
                        simulation_id=simulation_id,
                        topic_id=approved.topic_id,
                        topic_title_snapshot=approved.topic_title_snapshot,
                        order_index=approved.order_index,
                        question_type=approved.draft.question_type,
                        difficulty=approved.draft.difficulty,
                        stem=approved.draft.stem.strip(),
                        options_json=[opt.model_dump() for opt in approved.draft.options],
                        correct_answer=approved.draft.correct_answer,
                        general_scholium=approved.draft.general_scholium.strip(),
                        refinement_rounds=approved.refinement_rounds,
                    )
                    session.add(q_row)
                    await session.flush()

                    for citation in approved.draft.citations:
                        chunk_ctx = approved.chunks_by_id[citation.chunk_id]
                        session.add(
                            QuestionCitation(
                                id=uuid4(),
                                simulation_question_id=q_id,
                                chunk_id=citation.chunk_id,
                                option_label=citation.option_label,
                                quoted_excerpt=citation.quoted_excerpt.strip(),
                                work_title_snapshot=chunk_ctx.work_title,
                                author_snapshot=chunk_ctx.author,
                                chapter_snapshot=chunk_ctx.chapter,
                                section_snapshot=chunk_ctx.section,
                                page_start_snapshot=chunk_ctx.page_start,
                                page_end_snapshot=chunk_ctx.page_end,
                            )
                        )
                        total_citations += 1

                sim_row.status = SimulationStatus.READY.value
                sim_row.updated_at = utc_now()
                await session.commit()

            await ctx.report_progress(
                current=gen_request.requested_question_count,
                total=gen_request.requested_question_count,
                stage_code="completed",
                stage_message=(
                    f"Simulado pronto com {len(result.questions)} questões e "
                    f"{total_citations} citações verificáveis."
                ),
            )
            return {
                "simulation_id": str(simulation_id),
                "questions_generated": len(result.questions),
                "citations_created": total_citations,
                "total_generator_calls": result.total_generator_calls,
                "total_critic_calls": result.total_critic_calls,
                "re_retrieval_fallbacks": result.re_retrieval_fallbacks,
            }
        except JobCancelledError:
            await _mark_simulation_failed(ctx.session_factory, simulation_id=simulation_id)
            raise
        except Exception:
            await _mark_simulation_failed(ctx.session_factory, simulation_id=simulation_id)
            raise

    return handle_generate_simulation
