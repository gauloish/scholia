"""Offline DeepEval AI quality suite over Scholia's synthetic Golden Dataset v1.

Validates all four target quality gates defined in
``docs/specs/07-engineering-governance-and-testing.md`` (Section 8):
1. **Retrieval Recall@6** (``>= 0.85``): Deterministic Recall@6 + DeepEval
   ``ContextualRecallMetric``.
2. **Citation Faithfulness** (``>= 0.90``): DeepEval ``FaithfulnessMetric`` verifying that
   generated scholia and per-option explanations are strictly supported by cited chunks.
3. **Syllabus Alignment** (``>= 0.90``): DeepEval ``GEval`` (versioned rubric) verifying that
   the generated question directly assesses the requested syllabus topic.
4. **Answer Uniqueness & Quality** (``>= 0.90``): DeepEval ``GEval`` (versioned rubric)
   verifying a single unambiguous answer key, plausible distractors, and target language.

Run manually with real API keys via ``task eval`` (never executed in CI).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from qdrant_client import QdrantClient

from evals.conftest import EvalSessionCollector
from evals.dataset_loader import GoldenDataset, build_bibliography_chunks
from evals.live_adapters import EvalLiteLLMEmbeddingService, EvalLiteLLMGateway
from evals.reporting import (
    THRESHOLD_ANSWER_UNIQUENESS,
    THRESHOLD_CITATION_FAITHFULNESS,
    THRESHOLD_RETRIEVAL_RECALL_AT_6,
    THRESHOLD_SYLLABUS_ALIGNMENT,
    EvalCaseReport,
    MetricResult,
    compute_deterministic_recall_at_k,
)
from scholia.ai.agents.generator import BibliographyChunkContext, GeneratedQuestionDraft
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.retrieval.protocol import VectorPoint
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.ai.workflows.simulation_generation import (
    SimulationGenerationRequest,
    SimulationGenerationWorkflow,
    TopicSlotSpec,
)

SYLLABUS_ALIGNMENT_RUBRIC_V1 = (
    "Evaluate whether the generated exam question directly and substantively assesses the "
    "requested syllabus topic path given in the input. Deduct points if the question drifts "
    "to an unrelated topic, tests trivia outside the syllabus path, or misrepresents the "
    "domain scope."
)

ANSWER_UNIQUENESS_RUBRIC_V1 = (
    "Evaluate whether the generated exam question meets high examination-board quality: "
    "(1) exactly one option matches the declared correct_answer unambiguously with zero "
    "defensible alternative answers; (2) all distractors are plausible and mutually distinct; "
    "(3) the stem, options, and explanations are written strictly in the requested target "
    "language (e.g., pt-BR or en-US) with clear, formal academic phrasing."
)


@dataclass(frozen=True, slots=True)
class IndexedGoldenCorpus:
    """In-memory Qdrant hybrid index built from Golden Dataset v1 bibliography chunks.

    Attributes:
        owner_id (UUID): Synthetic tenant owner identifier.
        exam_id (UUID): Synthetic exam identifier.
        retriever (HybridRetriever): Hybrid retriever backed by live dense embeddings + BM25.
        chunks_by_id (dict[UUID, BibliographyChunkContext]): Full chunk metadata indexed by UUID.
        topic_ids_by_code (dict[str, UUID]): Deterministic mapping from syllabus code to topic UUID.
    """

    owner_id: UUID
    exam_id: UUID
    retriever: HybridRetriever
    chunks_by_id: dict[UUID, BibliographyChunkContext]
    topic_ids_by_code: dict[str, UUID]


def _infer_topic_codes_for_chapter(chapter: str | None) -> list[str]:
    """Map a Golden Dataset v1 chapter title to its corresponding syllabus leaf topic codes."""
    if not chapter:
        return []
    lowered = chapter.lower()
    if "capítulo 1" in lowered or "princípios" in lowered:
        return ["1.1"]
    if "capítulo 2" in lowered or "responsabilidade" in lowered:
        return ["1.2"]
    if "capítulo 3" in lowered or "atos administrativos" in lowered:
        return ["1.3"]
    if "capítulo 4" in lowered or "quórum" in lowered or "teorema cap" in lowered:
        return ["2.1"]
    if "capítulo 5" in lowered or "backoff" in lowered or "idempotência" in lowered:
        return ["2.2"]
    if "chapter 6" in lowered or "reciprocal rank fusion" in lowered:
        return ["2.3"]
    return []


def _format_generated_question_for_judge(draft: GeneratedQuestionDraft) -> str:
    """Serialize a ``GeneratedQuestionDraft`` into readable Markdown for LLM-as-a-Judge metrics."""
    lines: list[str] = [
        f"Question Type: {draft.question_type}",
        f"Difficulty: {draft.difficulty}",
        f"Stem:\n{draft.stem}",
        "",
        "Options and Per-Option Scholia:",
    ]
    for opt in draft.options:
        lines.append(f"- {opt.label}) {opt.text}\n  Explanation: {opt.explanation}")
    lines.extend(
        [
            "",
            f"Declared Correct Answer: {draft.correct_answer}",
            f"General Scholium:\n{draft.general_scholium}",
            "",
            "Citations:",
        ]
    )
    for cit in draft.citations:
        lines.append(f'- [{cit.option_label}] (chunk={cit.chunk_id}): "{cit.quoted_excerpt}"')
    return "\n".join(lines)


async def _build_indexed_corpus(
    dataset: GoldenDataset,
    embedding_service: EvalLiteLLMEmbeddingService,
) -> IndexedGoldenCorpus:
    """Chunk and index Golden Dataset v1 into an in-memory Qdrant hybrid collection."""
    owner_id = uuid4()
    exam_id = uuid4()
    job_id = uuid4()
    topic_ids_by_code = {topic.code: uuid4() for topic in dataset.topics}

    draft_chunks = build_bibliography_chunks(dataset)
    sparse_encoder = SparseBM25Encoder()
    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    await store.ensure_collection(embedding_service.dimensions)

    usage = UsageContext(
        owner_id=owner_id,
        exam_id=exam_id,
        job_id=job_id,
        agent_role="eval_indexer",
    )
    dense_vectors = await embedding_service.embed_texts(
        [draft.content for draft in draft_chunks],
        context=usage,
    )

    points: list[VectorPoint] = []
    chunks_by_id: dict[UUID, BibliographyChunkContext] = {}
    for draft, dense_vec in zip(draft_chunks, dense_vectors, strict=True):
        chunk_id = uuid4()
        topic_codes = _infer_topic_codes_for_chapter(draft.chapter)
        topic_ids = [str(topic_ids_by_code[code]) for code in topic_codes]
        sparse_vec = sparse_encoder.encode_document(draft.content)

        points.append(
            VectorPoint(
                point_id=chunk_id,
                dense_vector=dense_vec,
                sparse_vector=sparse_vec,
                payload={
                    "owner_id": str(owner_id),
                    "exam_id": str(exam_id),
                    "document_id": str(uuid4()),
                    "doc_type": "bibliography",
                    "topic_ids": topic_ids,
                    "is_active": True,
                    "work_title": draft.work_title,
                    "chapter": draft.chapter,
                    "section": draft.section,
                    "page_start": draft.page_start,
                },
            )
        )
        chunks_by_id[chunk_id] = BibliographyChunkContext(
            chunk_id=chunk_id,
            content=draft.content,
            work_title=draft.work_title,
            author=draft.author,
            chapter=draft.chapter,
            section=draft.section,
            page_start=draft.page_start,
            page_end=draft.page_end,
        )

    await store.upsert_points(points)
    retriever = HybridRetriever(
        vector_store=store,
        embedding_service=embedding_service,
        sparse_encoder=sparse_encoder,
    )
    return IndexedGoldenCorpus(
        owner_id=owner_id,
        exam_id=exam_id,
        retriever=retriever,
        chunks_by_id=chunks_by_id,
        topic_ids_by_code=topic_ids_by_code,
    )


async def test_hybrid_retrieval_recall_at_6(
    golden_dataset: GoldenDataset,
    eval_embedding_service: EvalLiteLLMEmbeddingService,
    eval_judge_model: str,
    eval_report_collector: EvalSessionCollector,
) -> None:
    """Validate Hybrid Retrieval Recall@6 (deterministic + DeepEval ``ContextualRecallMetric``).

    Args:
        golden_dataset (GoldenDataset): Loaded Golden Dataset v1.
        eval_embedding_service (EvalLiteLLMEmbeddingService): Live embedding adapter.
        eval_judge_model (str): Resolved DeepEval LLM judge model.
        eval_report_collector (EvalSessionCollector): Session report accumulator.
    """
    from deepeval.metrics import ContextualRecallMetric
    from deepeval.test_case import LLMTestCase

    corpus = await _build_indexed_corpus(golden_dataset, eval_embedding_service)
    usage = UsageContext(
        owner_id=corpus.owner_id,
        exam_id=corpus.exam_id,
        job_id=uuid4(),
        agent_role="eval_retriever",
    )

    retrieved_texts_by_case: dict[str, list[str]] = {}
    contextual_scores: list[float] = []

    for case in golden_dataset.retrieval_cases:
        hits = await corpus.retriever.search_bibliography(
            owner_id=corpus.owner_id,
            exam_id=corpus.exam_id,
            query_text=case.query,
            context=usage,
            final_limit=6,
        )
        contexts = [
            corpus.chunks_by_id[hit.point_id].content
            for hit in hits
            if hit.point_id in corpus.chunks_by_id
        ]
        retrieved_texts_by_case[case.id] = contexts

        expected_evidence = f"Chapter: {case.expected_chapter}. Key facts: " + "; ".join(
            case.expected_substrings
        )
        test_case = LLMTestCase(
            input=case.query,
            actual_output=contexts[0] if contexts else "",
            expected_output=expected_evidence,
            retrieval_context=contexts,
        )
        metric = ContextualRecallMetric(
            threshold=THRESHOLD_RETRIEVAL_RECALL_AT_6,
            model=eval_judge_model,
            include_reason=True,
        )
        metric.measure(test_case)
        ctx_score = float(metric.score or 0.0)
        contextual_scores.append(ctx_score)

        det_recall, _ = compute_deterministic_recall_at_k(
            [case],
            {case.id: contexts},
            k=6,
        )
        det_metric = MetricResult(
            name="Deterministic Recall@6",
            score=det_recall,
            threshold=THRESHOLD_RETRIEVAL_RECALL_AT_6,
            passed=det_recall >= THRESHOLD_RETRIEVAL_RECALL_AT_6,
            reason=(None if det_recall >= 1.0 else "Missing expected substrings in top-6 chunks."),
        )
        ctx_metric = MetricResult(
            name="Contextual Recall@6",
            score=ctx_score,
            threshold=THRESHOLD_RETRIEVAL_RECALL_AT_6,
            passed=bool(metric.is_successful()),
            reason=metric.reason,
        )
        eval_report_collector.cases.append(
            EvalCaseReport(
                case_id=case.id,
                category="retrieval",
                language=case.language,
                passed=det_metric.passed and ctx_metric.passed,
                metrics=[det_metric, ctx_metric],
                details={
                    "topic_code": case.topic_code,
                    "expected_chapter": case.expected_chapter,
                    "retrieved_count": len(contexts),
                },
            )
        )

    mean_det_recall, _ = compute_deterministic_recall_at_k(
        golden_dataset.retrieval_cases,
        retrieved_texts_by_case,
        k=6,
    )
    mean_contextual_recall = sum(contextual_scores) / len(contextual_scores)

    assert mean_det_recall >= THRESHOLD_RETRIEVAL_RECALL_AT_6, (
        f"Deterministic Recall@6 ({mean_det_recall:.4f}) fell below target "
        f"{THRESHOLD_RETRIEVAL_RECALL_AT_6:.2f}."
    )
    assert mean_contextual_recall >= THRESHOLD_RETRIEVAL_RECALL_AT_6, (
        f"Mean DeepEval ContextualRecall@6 ({mean_contextual_recall:.4f}) fell below target "
        f"{THRESHOLD_RETRIEVAL_RECALL_AT_6:.2f}."
    )


@pytest.mark.parametrize(
    ("topic_code", "board"),
    [
        ("1.2", "FGV"),
        ("2.3", "Technical Systems Board"),
    ],
)
async def test_generated_question_quality_gates(
    topic_code: str,
    board: str,
    golden_dataset: GoldenDataset,
    eval_embedding_service: EvalLiteLLMEmbeddingService,
    eval_llm_gateway: EvalLiteLLMGateway,
    eval_judge_model: str,
    eval_report_collector: EvalSessionCollector,
) -> None:
    """Validate end-to-end generation quality on PT-BR and EN-US Golden Dataset topics.

    Executes the real ``SimulationGenerationWorkflow`` (generator + validator + critic)
    and evaluates Citation Faithfulness, Syllabus Alignment, and Answer Uniqueness & Quality.

    Args:
        topic_code (str): Syllabus topic code (``"1.2"`` PT-BR or ``"2.3"`` EN-US).
        board (str): Target examination board style passed to the workflow.
        golden_dataset (GoldenDataset): Loaded Golden Dataset v1.
        eval_embedding_service (EvalLiteLLMEmbeddingService): Live embedding adapter.
        eval_llm_gateway (EvalLiteLLMGateway): Live LLM gateway adapter.
        eval_judge_model (str): Resolved DeepEval LLM judge model.
        eval_report_collector (EvalSessionCollector): Session report accumulator.
    """
    from deepeval.metrics import FaithfulnessMetric, GEval
    from deepeval.test_case import LLMTestCase, LLMTestCaseParams

    corpus = await _build_indexed_corpus(golden_dataset, eval_embedding_service)
    topic = golden_dataset.get_topic(topic_code)
    topic_uuid = corpus.topic_ids_by_code[topic.code]

    async def _in_memory_chunk_loader(
        exam_id: UUID,
        chunk_ids: Sequence[UUID],
        scores_by_id: dict[UUID, float],
    ) -> dict[UUID, BibliographyChunkContext]:
        _ = exam_id
        loaded: dict[UUID, BibliographyChunkContext] = {}
        for cid in chunk_ids:
            base = corpus.chunks_by_id.get(cid)
            if base is None:
                continue
            loaded[cid] = BibliographyChunkContext(
                chunk_id=base.chunk_id,
                content=base.content,
                work_title=base.work_title,
                author=base.author,
                chapter=base.chapter,
                section=base.section,
                page_start=base.page_start,
                page_end=base.page_end,
                rrf_score=scores_by_id.get(cid, 0.0),
            )
        return loaded

    workflow = SimulationGenerationWorkflow(
        llm_gateway=eval_llm_gateway,
        retriever=corpus.retriever,
        chunk_loader=_in_memory_chunk_loader,
    )
    request = SimulationGenerationRequest(
        owner_id=corpus.owner_id,
        exam_id=corpus.exam_id,
        job_id=uuid4(),
        target_language=topic.language,
        board=board,
        question_format="multiple_choice",
        options_count=5,
        difficulty="medium",
        requested_question_count=1,
        use_past_exam_style=False,
        topics=[
            TopicSlotSpec(
                topic_id=topic_uuid,
                topic_title=topic.title,
                topic_path=topic.topic_path,
            )
        ],
    )

    result = await workflow.run(request)
    approved = result.questions[0]
    draft = approved.draft

    cited_chunk_ids = list(dict.fromkeys(cit.chunk_id for cit in draft.citations))
    retrieval_context = [
        approved.chunks_by_id[cid].content
        for cid in cited_chunk_ids
        if cid in approved.chunks_by_id
    ]
    formatted_question = _format_generated_question_for_judge(draft)
    prompt_spec = (
        f"Syllabus Topic Path: {topic.topic_path}\n"
        f"Target Language: {topic.language}\n"
        f"Board Style: {board}\n"
        "Format: multiple_choice (5 options, exactly 1 unambiguously correct answer)"
    )

    test_case = LLMTestCase(
        input=prompt_spec,
        actual_output=formatted_question,
        retrieval_context=retrieval_context,
    )

    faithfulness = FaithfulnessMetric(
        threshold=THRESHOLD_CITATION_FAITHFULNESS,
        model=eval_judge_model,
        include_reason=True,
    )
    syllabus_alignment = GEval(
        name="Syllabus Alignment",
        criteria=SYLLABUS_ALIGNMENT_RUBRIC_V1,
        evaluation_params=[LLMTestCaseParams.INPUT, LLMTestCaseParams.ACTUAL_OUTPUT],
        threshold=THRESHOLD_SYLLABUS_ALIGNMENT,
        model=eval_judge_model,
    )
    answer_uniqueness = GEval(
        name="Answer Uniqueness & Quality",
        criteria=ANSWER_UNIQUENESS_RUBRIC_V1,
        evaluation_params=[
            LLMTestCaseParams.INPUT,
            LLMTestCaseParams.ACTUAL_OUTPUT,
            LLMTestCaseParams.RETRIEVAL_CONTEXT,
        ],
        threshold=THRESHOLD_ANSWER_UNIQUENESS,
        model=eval_judge_model,
    )

    faithfulness.measure(test_case)
    syllabus_alignment.measure(test_case)
    answer_uniqueness.measure(test_case)

    metrics = [
        MetricResult(
            name="Citation Faithfulness",
            score=float(faithfulness.score or 0.0),
            threshold=THRESHOLD_CITATION_FAITHFULNESS,
            passed=bool(faithfulness.is_successful()),
            reason=faithfulness.reason,
        ),
        MetricResult(
            name="Syllabus Alignment",
            score=float(syllabus_alignment.score or 0.0),
            threshold=THRESHOLD_SYLLABUS_ALIGNMENT,
            passed=bool(syllabus_alignment.is_successful()),
            reason=syllabus_alignment.reason,
        ),
        MetricResult(
            name="Answer Uniqueness & Quality",
            score=float(answer_uniqueness.score or 0.0),
            threshold=THRESHOLD_ANSWER_UNIQUENESS,
            passed=bool(answer_uniqueness.is_successful()),
            reason=answer_uniqueness.reason,
        ),
    ]

    case_passed = all(m.passed for m in metrics)
    eval_report_collector.cases.append(
        EvalCaseReport(
            case_id=f"gen-topic-{topic.code}",
            category="generation",
            language=topic.language,
            passed=case_passed,
            metrics=metrics,
            details={
                "topic_path": topic.topic_path,
                "correct_answer": draft.correct_answer,
                "citations_count": len(draft.citations),
                "refinement_rounds": approved.refinement_rounds,
                "generator_calls": result.total_generator_calls,
                "critic_calls": result.total_critic_calls,
            },
        )
    )

    for metric in metrics:
        assert metric.passed, (
            f"{metric.name} failed for topic '{topic.code}' ({topic.language}): "
            f"score={metric.score:.4f} < {metric.threshold:.2f} ({metric.reason})"
        )
