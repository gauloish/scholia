from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

import pytest
from qdrant_client import QdrantClient
from tests.fakes.embeddings import FakeEmbeddingService
from tests.fakes.llm import FakeLLMGateway

from scholia.ai.agents.critic import (
    CriticIssue,
    CriticVerdict,
    format_critic_feedback,
    is_verdict_approved,
)
from scholia.ai.agents.generator import (
    BibliographyChunkContext,
    CitationDraft,
    FewShotExampleContext,
    GeneratedOptionDraft,
    GeneratedQuestionDraft,
    QuestionGenerationInput,
    render_generator_user_prompt,
)
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.llm.traces import AgentTraceRecord
from scholia.ai.prompts.loader import load_prompt
from scholia.ai.retrieval.protocol import VectorPoint
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.ai.workflows.simulation_generation import (
    ApprovedQuestionResult,
    SimulationGenerationRequest,
    SimulationGenerationWorkflow,
    TopicSlotSpec,
    plan_question_slots,
)
from scholia.ai.workflows.validator import (
    ProgrammaticQuestionValidator,
    compute_excerpt_overlap,
    compute_trigram_jaccard,
    has_orphan_visual_reference,
)
from scholia.core.errors import BudgetExceededError
from scholia.db.base import TraceStatus
from scholia.modules.jobs.errors import JobCancelledError, JobExecutionError


def _make_chunk(
    *,
    chunk_id: UUID | None = None,
    content: str | None = None,
    work_title: str = "Curso de Direito Administrativo",
    chapter: str = "Capítulo 4 — Responsabilidade Civil",
    page_start: int = 42,
    page_end: int = 43,
) -> BibliographyChunkContext:
    return BibliographyChunkContext(
        chunk_id=chunk_id or uuid4(),
        content=content
        or (
            "O Art. 37, § 6º da Constituição Federal consagra a responsabilidade civil objetiva "
            "das pessoas jurídicas de direito público e das de direito privado prestadoras de "
            "serviços públicos pelos danos que seus agentes, nessa qualidade, causarem a "
            "terceiros, assegurado o direito de regresso contra o responsável nos casos de "
            "dolo ou culpa."
        ),
        work_title=work_title,
        author="Maria Sylvia",
        chapter=chapter,
        section="Teoria do Risco Administrativo",
        page_start=page_start,
        page_end=page_end,
        rrf_score=0.032,
    )


def _make_mc_draft(
    *,
    chunk_id: UUID,
    stem: str = (
        "À luz do Art. 37, § 6º da Constituição Federal, sobre a responsabilidade civil do "
        "Estado pelos danos causados por seus agentes, assinale a alternativa correta:"
    ),
    options_count: int = 4,
    correct_answer: str = "A",
    quoted_excerpt: str = (
        "responsabilidade civil objetiva das pessoas jurídicas de direito público e das de "
        "direito privado prestadoras de serviços públicos"
    ),
    difficulty: Literal["easy", "medium", "hard"] = "medium",
) -> GeneratedQuestionDraft:
    labels = [chr(ord("A") + i) for i in range(options_count)]
    options = [
        GeneratedOptionDraft(
            label=lbl,
            text=f"Alternativa {lbl} sobre responsabilidade civil estatal.",
            explanation=f"Justificativa fundamentada para a alternativa {lbl} conforme doutrina.",
        )
        for lbl in labels
    ]
    return GeneratedQuestionDraft(
        question_type="multiple_choice",
        difficulty=difficulty,
        stem=stem,
        options=options,
        correct_answer=correct_answer,
        general_scholium=(
            "A Constituição Federal adota a responsabilidade objetiva sob a teoria do risco "
            "administrativo, garantindo ação regressiva em caso de dolo ou culpa do agente."
        ),
        citations=[
            CitationDraft(
                chunk_id=chunk_id,
                option_label=correct_answer if correct_answer in labels else "GENERAL",
                quoted_excerpt=quoted_excerpt,
            )
        ],
    )


def _make_approved_verdict() -> CriticVerdict:
    return CriticVerdict(
        syllabus_alignment_ok=True,
        single_unambiguous_answer_ok=True,
        scholia_faithfulness_ok=True,
        language_and_style_ok=True,
        approved=True,
        issues=[],
    )


# ---------------------------------------------------------------------------
# ProgrammaticQuestionValidator (0 Tokens) — All 5 Anti-Hallucination Rules
# ---------------------------------------------------------------------------


def test_programmatic_validator_passes_valid_mc_and_true_false_drafts() -> None:
    validator = ProgrammaticQuestionValidator()
    chunk = _make_chunk()
    chunks_by_id = {chunk.chunk_id: chunk}

    # 4-option multiple choice
    mc4 = _make_mc_draft(chunk_id=chunk.chunk_id, options_count=4)
    res_mc4 = validator.validate(
        mc4,
        expected_format="multiple_choice",
        expected_options_count=4,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert res_mc4.valid is True
    assert res_mc4.issues == []

    # 5-option multiple choice
    mc5 = _make_mc_draft(chunk_id=chunk.chunk_id, options_count=5, correct_answer="E")
    res_mc5 = validator.validate(
        mc5,
        expected_format="multiple_choice",
        expected_options_count=5,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert res_mc5.valid is True

    # true_false with TRUE and FALSE option explanations
    tf_draft = GeneratedQuestionDraft(
        question_type="true_false",
        difficulty="easy",
        stem=(
            "As pessoas jurídicas de direito público respondem objetivamente pelos danos "
            "causados por seus agentes a terceiros, assegurado o direito de regresso."
        ),
        options=[
            GeneratedOptionDraft(
                label="TRUE",
                text="Certo",
                explanation="Assertiva correta conforme texto expresso do Art. 37, § 6º da CF.",
            ),
            GeneratedOptionDraft(
                label="FALSE",
                text="Errado",
                explanation="Incorreto marcar errado, pois a responsabilidade estatal é objetiva.",
            ),
        ],
        correct_answer="TRUE",
        general_scholium=(
            "O Art. 37, § 6º consagra a responsabilidade objetiva estatal e o direito de regresso."
        ),
        citations=[
            CitationDraft(
                chunk_id=chunk.chunk_id,
                option_label="GENERAL",
                quoted_excerpt=(
                    "assegurado o direito de regresso contra o responsável nos casos de dolo"
                ),
            )
        ],
    )
    res_tf = validator.validate(
        tf_draft,
        expected_format="true_false",
        expected_options_count=5,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert res_tf.valid is True


def test_programmatic_validator_catches_all_five_defect_classes() -> None:
    validator = ProgrammaticQuestionValidator()
    chunk = _make_chunk()
    chunks_by_id = {chunk.chunk_id: chunk}

    # 1a. chunk_id not in retrieved context
    bad_chunk_draft = _make_mc_draft(chunk_id=uuid4())
    r1a = validator.validate(
        bad_chunk_draft,
        expected_format="multiple_choice",
        expected_options_count=4,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert not r1a.valid
    assert any(i.code == "chunk_not_in_retrieved_context" for i in r1a.issues)

    # 1b. chunk_id in retrieved context, but inactive/missing in PostgreSQL for exam
    r1b = validator.validate(
        _make_mc_draft(chunk_id=chunk.chunk_id),
        expected_format="multiple_choice",
        expected_options_count=4,
        retrieved_chunks_by_id=chunks_by_id,
        active_exam_chunk_ids=set(),
    )
    assert not r1b.valid
    assert any(i.code == "chunk_not_active_in_exam_db" for i in r1b.issues)

    # 2. Fabricated quoted_excerpt attached to a REAL chunk_id (< 60% overlap)
    fabricated = _make_mc_draft(
        chunk_id=chunk.chunk_id,
        quoted_excerpt=(
            "A licitação dispensável ocorre exclusivamente nas contratações de obras emergenciais."
        ),
    )
    r2 = validator.validate(
        fabricated,
        expected_format="multiple_choice",
        expected_options_count=4,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert not r2.valid
    assert any(i.code == "fabricated_excerpt" for i in r2.issues)
    assert compute_excerpt_overlap("direito " * 20, chunk.content) < 0.60

    # 3. Format mismatch, wrong options count, invalid answer key
    wrong_count = _make_mc_draft(chunk_id=chunk.chunk_id, options_count=4)
    r3 = validator.validate(
        wrong_count,
        expected_format="multiple_choice",
        expected_options_count=5,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert not r3.valid
    assert any(i.code == "invalid_option_labels" for i in r3.issues)

    r3_tf = validator.validate(
        wrong_count,
        expected_format="true_false",
        expected_options_count=4,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert any(i.code == "format_mismatch" for i in r3_tf.issues)
    assert any(i.code == "invalid_correct_answer" for i in r3_tf.issues)
    assert any(i.code == "invalid_true_false_options" for i in r3_tf.issues)

    # 4. Orphan visual reference in stem or option text
    visual_stem = _make_mc_draft(
        chunk_id=chunk.chunk_id,
        stem="Observe a figura abaixo sobre o esquema de responsabilidade estatal e assinale:",
    )
    r4 = validator.validate(
        visual_stem,
        expected_format="multiple_choice",
        expected_options_count=4,
        retrieved_chunks_by_id=chunks_by_id,
    )
    assert not r4.valid
    assert any(i.code == "orphan_visual_reference" for i in r4.issues)
    assert has_orphan_visual_reference("Conforme a imagem apresentada, conclui-se que:")
    assert has_orphan_visual_reference("See the chart below to answer the question.")
    assert not has_orphan_visual_reference("Analise o dispositivo constitucional transcrito.")

    # 5. Intra-simulation duplicate stem (3-gram Jaccard >= 0.75)
    approved_stem = (
        "À luz do Art. 37, § 6º da Constituição Federal, sobre a responsabilidade civil do "
        "Estado pelos danos causados por seus agentes, assinale a alternativa correta:"
    )
    near_dup = _make_mc_draft(chunk_id=chunk.chunk_id, stem=approved_stem)
    r5 = validator.validate(
        near_dup,
        expected_format="multiple_choice",
        expected_options_count=4,
        retrieved_chunks_by_id=chunks_by_id,
        existing_stems=[approved_stem],
    )
    assert not r5.valid
    assert any(i.code == "duplicate_stem" for i in r5.issues)
    assert compute_trigram_jaccard("abc def ghi", "abc def ghi") == pytest.approx(1.0)
    assert compute_trigram_jaccard("curto um", "curto dois") < 0.75
    assert compute_trigram_jaccard("", "texto") == 0.0


# ---------------------------------------------------------------------------
# Prompts, Critic Approval Rule & Slot Planning
# ---------------------------------------------------------------------------


def test_prompts_critic_approval_enforcement_and_slot_planner() -> None:
    assert "GeneratedQuestionDraft" in load_prompt("v1", "question_generator")
    assert "CriticVerdict" in load_prompt("v1", "question_critic")

    # Critic approval requires ALL 4 dimensions + approved=True + zero blocking issues
    ok_with_minor = CriticVerdict(
        syllabus_alignment_ok=True,
        single_unambiguous_answer_ok=True,
        scholia_faithfulness_ok=True,
        language_and_style_ok=True,
        approved=True,
        issues=[
            CriticIssue(
                severity="minor",
                field="stem",
                reason="Slightly wordy introductory clause in stem.",
                fix_instruction="Optionally tighten the opening sentence.",
            )
        ],
    )
    assert is_verdict_approved(ok_with_minor) is True

    # approved=True with a blocking issue -> MUST be rejected in code!
    sneaky_blocking = ok_with_minor.model_copy(
        update={
            "issues": [
                CriticIssue(
                    severity="blocking",
                    field="citations",
                    reason="Citation does not justify distractor C.",
                    fix_instruction="Align distractor C explanation with chunk text.",
                )
            ]
        }
    )
    assert is_verdict_approved(sneaky_blocking) is False
    assert "BLOCKING" in format_critic_feedback(sneaky_blocking)[0]

    # approved=True with scholia_faithfulness_ok=False -> MUST be rejected in code!
    inconsistent = CriticVerdict(
        syllabus_alignment_ok=True,
        single_unambiguous_answer_ok=True,
        scholia_faithfulness_ok=False,
        language_and_style_ok=True,
        approved=True,
        issues=[],
    )
    assert is_verdict_approved(inconsistent) is False
    assert "scholia faithfulness" in format_critic_feedback(inconsistent)[0]

    # Generator prompt rendering includes target_language, rigid chunk header, few-shots & feedback
    chunk = _make_chunk()
    prompt_text = render_generator_user_prompt(
        QuestionGenerationInput(
            target_language="en-US",
            board="FGV",
            question_format="multiple_choice",
            options_count=5,
            difficulty="hard",
            topic_path="Public Law > State Liability",
            chunks=[chunk],
            few_shot_examples=[
                FewShotExampleContext(
                    question_id=uuid4(),
                    stem="Past FGV stem",
                    options=[{"label": "A", "text": "Opt A"}],
                    correct_answer="A",
                    board="FGV",
                    exam_year=2025,
                )
            ],
            previous_stems=["Previous stem summary"],
            refinement_feedback=["Fix citation overlap"],
        )
    )
    assert "- target_language: en-US" in prompt_text
    assert f"[CHUNK_ID: {chunk.chunk_id} | Work: {chunk.work_title}" in prompt_text
    assert "FEW_SHOT_PAST_EXAM_STYLE_EXAMPLES" in prompt_text
    assert "PREVIOUSLY_APPROVED_STEMS" in prompt_text
    assert "REFINEMENT_FEEDBACK" in prompt_text

    # Slot planner: round-robin + mixed difficulty (25/50/25)
    t1 = TopicSlotSpec(topic_id=uuid4(), topic_title="T1", topic_path="A > T1")
    t2 = TopicSlotSpec(topic_id=uuid4(), topic_title="T2", topic_path="A > T2")
    t3 = TopicSlotSpec(topic_id=uuid4(), topic_title="T3", topic_path="A > T3")

    slots = plan_question_slots([t1, t2, t3], requested_count=8, difficulty="mixed")
    assert len(slots) == 8
    assert [s.topic.topic_title for s in slots] == ["T1", "T2", "T3", "T1", "T2", "T3", "T1", "T2"]
    diffs = [s.difficulty for s in slots]
    assert diffs.count("easy") == 2
    assert diffs.count("medium") == 4
    assert diffs.count("hard") == 2

    fixed_slots = plan_question_slots([t1], requested_count=3, difficulty="hard")
    assert all(s.difficulty == "hard" for s in fixed_slots)

    with pytest.raises(ValueError, match="At least one"):
        plan_question_slots([], requested_count=1, difficulty="mixed")
    with pytest.raises(ValueError, match="requested_count"):
        plan_question_slots([t1], requested_count=0, difficulty="mixed")


# ---------------------------------------------------------------------------
# SimulationGenerationWorkflow — Direct, Refinement, Re-Retrieval & Aborts
# ---------------------------------------------------------------------------


async def _seed_qdrant_chunks(
    *,
    owner_id: UUID,
    exam_id: UUID,
    topic_id: UUID,
    chunks: list[BibliographyChunkContext],
    embedder: FakeEmbeddingService,
    store: QdrantVectorStore,
) -> None:
    await store.ensure_collection(dimensions=embedder.dimensions)
    encoder = SparseBM25Encoder()
    ctx = UsageContext(owner_id=owner_id, exam_id=exam_id, job_id=None, agent_role="embedding")
    points = [
        VectorPoint(
            point_id=c.chunk_id,
            dense_vector=await embedder.embed_query(c.content, context=ctx),
            sparse_vector=encoder.encode_document(c.content),
            payload={
                "owner_id": str(owner_id),
                "exam_id": str(exam_id),
                "doc_type": "bibliography",
                "document_id": str(uuid4()),
                "topic_ids": [str(topic_id)],
                "is_active": True,
                "work_title": c.work_title,
                "page_start": c.page_start,
            },
        )
        for c in chunks
    ]
    await store.upsert_points(points)


async def test_workflow_direct_approval_refinement_loop_and_re_retrieval_fallback() -> None:
    owner_id = uuid4()
    exam_id = uuid4()
    job_id = uuid4()
    topic_id = uuid4()

    chunk_1 = _make_chunk(
        page_start=10,
        page_end=10,
        content=(
            "Responsabilidade civil objetiva do Estado no Art. 37 § 6º da CF/88: "
            "pessoas jurídicas de direito público respondem objetivamente pelos danos "
            "causados por seus agentes a terceiros."
        ),
    )
    chunk_2 = _make_chunk(
        page_start=25,
        page_end=26,
        content=(
            "Responsabilidade civil objetiva excludentes do nexo causal: culpa exclusiva da "
            "vítima, caso fortuito e força maior afastam o dever de indenizar do Estado."
        ),
    )
    all_chunks = {chunk_1.chunk_id: chunk_1, chunk_2.chunk_id: chunk_2}

    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    embedder = FakeEmbeddingService(dimensions=64)
    await _seed_qdrant_chunks(
        owner_id=owner_id,
        exam_id=exam_id,
        topic_id=topic_id,
        chunks=[chunk_1, chunk_2],
        embedder=embedder,
        store=store,
    )
    retriever = HybridRetriever(vector_store=store, embedding_service=embedder)

    async def _chunk_loader(
        _exam_id: UUID,
        chunk_ids: list[UUID] | tuple[UUID, ...],
        scores: dict[UUID, float],
    ) -> dict[UUID, BibliographyChunkContext]:
        return {cid: all_chunks[cid] for cid in chunk_ids if cid in all_chunks}

    traces: list[AgentTraceRecord] = []

    async def _trace_recorder(rec: AgentTraceRecord) -> None:
        traces.append(rec)

    approved_events: list[tuple[int, int]] = []

    async def _on_approved(_q: ApprovedQuestionResult, done: int, total: int) -> None:
        approved_events.append((done, total))

    # --- Scenario 1: Programmatic rejection (round 0, skips critic!) -> Critic rejection
    # (round 1) -> Approved on round 2 ---
    gateway = FakeLLMGateway()
    # Round 0: fabricated excerpt -> caught by ProgrammaticQuestionValidator (0 critic calls!)
    gateway.enqueue_structured(
        _make_mc_draft(
            chunk_id=chunk_1.chunk_id,
            quoted_excerpt="Texto completamente fabricado sem relação com o livro.",
        )
    )
    # Round 1: valid draft -> sent to Critic -> Critic rejects with blocking issue
    gateway.enqueue_structured(
        _make_mc_draft(
            chunk_id=chunk_1.chunk_id,
            quoted_excerpt=(
                "pessoas jurídicas de direito público respondem objetivamente pelos danos"
            ),
        )
    )
    gateway.enqueue_structured(
        CriticVerdict(
            syllabus_alignment_ok=True,
            single_unambiguous_answer_ok=False,
            scholia_faithfulness_ok=True,
            language_and_style_ok=True,
            approved=False,
            issues=[
                CriticIssue(
                    severity="blocking",
                    field="options",
                    reason="Distractor B is partially ambiguous with option A.",
                    fix_instruction="Make distractor B clearly contradict objective liability.",
                )
            ],
        )
    )
    # Round 2: refined draft -> Validator passes -> Critic approves!
    gateway.enqueue_structured(
        _make_mc_draft(
            chunk_id=chunk_1.chunk_id,
            stem=(
                "Considerando a teoria do risco administrativo prevista no Art. 37, § 6º, "
                "assinale a alternativa correta acerca da responsabilidade civil estatal:"
            ),
            quoted_excerpt=(
                "pessoas jurídicas de direito público respondem objetivamente pelos danos"
            ),
        )
    )
    gateway.enqueue_structured(_make_approved_verdict())

    workflow = SimulationGenerationWorkflow(
        llm_gateway=gateway,
        retriever=retriever,
        chunk_loader=_chunk_loader,  # type: ignore[arg-type]
        trace_recorder=_trace_recorder,
        max_refinement_rounds=2,
    )
    req = SimulationGenerationRequest(
        owner_id=owner_id,
        exam_id=exam_id,
        job_id=job_id,
        target_language="pt-BR",
        board="FGV",
        question_format="multiple_choice",
        options_count=4,
        difficulty="medium",
        requested_question_count=1,
        use_past_exam_style=False,
        topics=[
            TopicSlotSpec(
                topic_id=topic_id,
                topic_title="Responsabilidade Civil",
                topic_path="Direito Administrativo > Responsabilidade Civil Objetiva do Estado",
            )
        ],
    )
    res = await workflow.run(req, on_question_approved=_on_approved)

    assert len(res.questions) == 1
    assert res.questions[0].refinement_rounds == 2
    assert res.total_generator_calls == 3
    assert res.total_critic_calls == 2  # Round 0 skipped critic!
    assert res.re_retrieval_fallbacks == 0
    assert approved_events == [(1, 1)]
    assert len(traces) == 5  # gen(rej), gen(ok), crit(rej), gen(ok), crit(ok)
    assert traces[0].status == TraceStatus.REJECTED
    assert traces[-1].status == TraceStatus.SUCCESS

    # --- Scenario 2: Re-retrieval fallback when primary chunk fails refinement ---
    # Seed a 3rd distinct chunk; mock retriever returning chunk_1 first, then chunk_2 on exclude.
    gateway_fb = FakeLLMGateway()
    # Attempt 0, round 0 (max_refinement_rounds=0): critic rejects chunk_1 draft
    gateway_fb.enqueue_structured(
        _make_mc_draft(
            chunk_id=chunk_1.chunk_id,
            quoted_excerpt=(
                "pessoas jurídicas de direito público respondem objetivamente pelos danos"
            ),
        )
    )
    gateway_fb.enqueue_structured(
        CriticVerdict(
            syllabus_alignment_ok=False,
            single_unambiguous_answer_ok=True,
            scholia_faithfulness_ok=True,
            language_and_style_ok=True,
            approved=False,
            issues=[
                CriticIssue(
                    severity="blocking",
                    field="syllabus",
                    reason="Angle too superficial for this chunk.",
                    fix_instruction="Retrieve another angle covering causal exclusions.",
                )
            ],
        )
    )
    # Attempt 1 (re-retrieval excludes chunk_1 -> returns chunk_2!), round 0: approved!
    gateway_fb.enqueue_structured(
        _make_mc_draft(
            chunk_id=chunk_2.chunk_id,
            stem=(
                "No regime da responsabilidade civil objetiva, qual excludente afasta o "
                "nexo causal e o consequente dever de indenizar do Estado?"
            ),
            quoted_excerpt="culpa exclusiva da vítima, caso fortuito e força maior afastam o dever",
        )
    )
    gateway_fb.enqueue_structured(_make_approved_verdict())

    class _TwoStageRetriever(HybridRetriever):
        async def search_bibliography(self, **kwargs: object) -> list[object]:  # type: ignore[override]
            from scholia.ai.retrieval.protocol import RetrievedPoint

            excluded = set(kwargs.get("exclude_point_ids", ()))  # type: ignore[arg-type]
            if chunk_1.chunk_id not in excluded:
                return [RetrievedPoint(point_id=chunk_1.chunk_id, score=0.03, payload={})]
            return [RetrievedPoint(point_id=chunk_2.chunk_id, score=0.029, payload={})]

    fb_workflow = SimulationGenerationWorkflow(
        llm_gateway=gateway_fb,
        retriever=_TwoStageRetriever(vector_store=store, embedding_service=embedder),
        chunk_loader=_chunk_loader,  # type: ignore[arg-type]
        max_refinement_rounds=0,
    )
    fb_res = await fb_workflow.run(req)
    assert len(fb_res.questions) == 1
    assert fb_res.re_retrieval_fallbacks == 1
    assert fb_res.questions[0].draft.citations[0].chunk_id == chunk_2.chunk_id


async def test_workflow_aborts_cleanly_on_budget_cap_cancellation_and_quality_failure() -> None:
    owner_id = uuid4()
    exam_id = uuid4()
    job_id = uuid4()
    topic_id = uuid4()
    chunk = _make_chunk()

    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    embedder = FakeEmbeddingService(dimensions=64)
    await _seed_qdrant_chunks(
        owner_id=owner_id,
        exam_id=exam_id,
        topic_id=topic_id,
        chunks=[chunk],
        embedder=embedder,
        store=store,
    )
    retriever = HybridRetriever(vector_store=store, embedding_service=embedder)

    async def _loader(
        _exam_id: UUID,
        chunk_ids: list[UUID] | tuple[UUID, ...],
        _scores: dict[UUID, float],
    ) -> dict[UUID, BibliographyChunkContext]:
        return {chunk.chunk_id: chunk} if chunk.chunk_id in chunk_ids else {}

    req = SimulationGenerationRequest(
        owner_id=owner_id,
        exam_id=exam_id,
        job_id=job_id,
        target_language="pt-BR",
        board=None,
        question_format="multiple_choice",
        options_count=4,
        difficulty="easy",
        requested_question_count=1,
        use_past_exam_style=False,
        topics=[
            TopicSlotSpec(
                topic_id=topic_id,
                topic_title="Responsabilidade Civil",
                topic_path="Direito Administrativo > Responsabilidade Civil Objetiva",
            )
        ],
    )

    # 1. Budget cap exceeded before first call -> BudgetExceededError, 0 calls made
    budget_gateway = FakeLLMGateway(job_cap_usd=Decimal("1.00"))
    budget_gateway.set_job_spend(job_id, Decimal("1.00"))
    wf_budget = SimulationGenerationWorkflow(
        llm_gateway=budget_gateway,
        retriever=retriever,
        chunk_loader=_loader,  # type: ignore[arg-type]
    )
    with pytest.raises(BudgetExceededError):
        await wf_budget.run(req)
    assert budget_gateway.recorded_calls == []

    # 2. Cooperative cancellation aborts immediately
    cancel_gateway = FakeLLMGateway()
    wf_cancel = SimulationGenerationWorkflow(
        llm_gateway=cancel_gateway,
        retriever=retriever,
        chunk_loader=_loader,  # type: ignore[arg-type]
    )

    async def _cancel_now() -> None:
        raise JobCancelledError("Cancelled by user.")

    with pytest.raises(JobCancelledError):
        await wf_cancel.run(req, check_cancelled=_cancel_now)
    assert cancel_gateway.recorded_calls == []

    # 3. Exhausting refinement + re-retrieval aborts with generation_quality_threshold_failed
    fail_gateway = FakeLLMGateway()
    fail_gateway.enqueue_structured(
        _make_mc_draft(chunk_id=uuid4())  # Invalid chunk_id -> rejected programmatically
    )
    wf_fail = SimulationGenerationWorkflow(
        llm_gateway=fail_gateway,
        retriever=retriever,
        chunk_loader=_loader,  # type: ignore[arg-type]
        max_refinement_rounds=0,
    )
    with pytest.raises(JobExecutionError) as exc_info:
        await wf_fail.run(req)
    assert exc_info.value.error_code == "generation_quality_threshold_failed"
    assert exc_info.value.retryable is False
