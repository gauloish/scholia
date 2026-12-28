"""Deterministic $0 CI tests validating the Golden Dataset v1, reporting, and eval isolation.

Ensures the offline evaluation scaffold stays healthy and strictly isolated from automated
CI and production Docker builds without importing ``deepeval`` or performing network calls.
"""

from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from evals.dataset_loader import (
    DEFAULT_DATASET_VERSION,
    build_bibliography_chunks,
    load_golden_dataset,
)
from evals.live_adapters import EvalCostTracker
from evals.reporting import (
    THRESHOLD_CITATION_FAITHFULNESS,
    THRESHOLD_RETRIEVAL_RECALL_AT_6,
    EvalCaseReport,
    MetricResult,
    build_suite_report,
    compute_deterministic_recall_at_k,
    render_markdown_summary,
    write_eval_reports,
)
from qdrant_client import QdrantClient
from tests.fakes.embeddings import FakeEmbeddingService

from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.retrieval.protocol import VectorPoint
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.ai.retrieval.retriever import HybridRetriever
from scholia.core.errors import BudgetExceededError
from scholia.modules.ingestion.chunkers.answer_key_parser import parse_answer_key_text
from scholia.modules.ingestion.chunkers.past_exam_segmenter import segment_past_exam_pages
from scholia.modules.ingestion.parsers.protocol import ParseOptions
from scholia.modules.ingestion.parsers.text_parser import parse_text_file

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = REPO_ROOT / "backend"


def test_golden_dataset_v1_structure_and_parsing() -> None:
    dataset = load_golden_dataset(DEFAULT_DATASET_VERSION)

    assert dataset.version == "v1"
    assert len(dataset.topics) == 6
    disciplines = {topic.discipline for topic in dataset.topics}
    assert len(disciplines) == 2

    en_topic = dataset.get_topic("2.3")
    assert en_topic.language == "en-US"
    assert "Reciprocal Rank Fusion" in en_topic.title

    pt_topic = dataset.get_topic("1.2")
    assert pt_topic.language == "pt-BR"

    with pytest.raises(KeyError):
        dataset.get_topic("9.9")

    assert len(dataset.retrieval_cases) == 7
    languages = {case.language for case in dataset.retrieval_cases}
    assert languages == {"pt-BR", "en-US"}

    # Validate production bibliography chunker over both synthetic volumes
    chunks = build_bibliography_chunks(dataset)
    assert len(chunks) >= 6
    combined_bib = "\n".join(chunk.content for chunk in chunks)
    assert "R + W > N" in combined_bib
    assert "t_n = t_0" in combined_bib
    assert "Reciprocal Rank Fusion" in combined_bib
    assert all(len(chunk.content_hash) == 64 for chunk in chunks)
    assert all(chunk.chapter is not None for chunk in chunks)

    # Validate production past-exam segmenter and answer-key parser
    parsed_past_exam = parse_text_file(dataset.past_exam_path, "text/markdown", ParseOptions())
    segmented = segment_past_exam_pages(parsed_past_exam.pages)
    assert len(segmented) == 6
    assert [q.question_number for q in segmented] == ["1", "2", "3", "4", "5", "6"]

    mc_answers = parse_answer_key_text(
        "\n".join(dataset.answer_key_text.splitlines()[:4]),
        question_format="multiple_choice",
    )
    tf_answers = parse_answer_key_text(
        "\n".join(dataset.answer_key_text.splitlines()[4:]),
        question_format="true_false",
    )
    assert mc_answers == {"1": "E", "2": "C", "3": "C", "4": "C"}
    assert tf_answers == {"5": "FALSE", "6": "TRUE"}


def test_load_golden_dataset_missing_version_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_golden_dataset("v999", datasets_root=tmp_path)


async def test_golden_dataset_deterministic_hybrid_recall_at_6() -> None:
    dataset = load_golden_dataset("v1")
    chunks = build_bibliography_chunks(dataset)

    owner_id = uuid4()
    exam_id = uuid4()
    usage = UsageContext(
        owner_id=owner_id,
        exam_id=exam_id,
        job_id=None,
        agent_role="eval_unit_test",
    )

    embeddings = FakeEmbeddingService(dimensions=64)
    sparse_encoder = SparseBM25Encoder()
    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    await store.ensure_collection(embeddings.dimensions)

    dense_vectors = await embeddings.embed_texts([c.content for c in chunks], context=usage)
    content_by_id: dict[str, str] = {}
    points: list[VectorPoint] = []
    for chunk, dense in zip(chunks, dense_vectors, strict=True):
        point_id = uuid4()
        content_by_id[str(point_id)] = chunk.content
        points.append(
            VectorPoint(
                point_id=point_id,
                dense_vector=dense,
                sparse_vector=sparse_encoder.encode_document(chunk.content),
                payload={
                    "owner_id": str(owner_id),
                    "exam_id": str(exam_id),
                    "document_id": str(uuid4()),
                    "doc_type": "bibliography",
                    "topic_ids": [],
                    "is_active": True,
                    "chapter": chunk.chapter,
                    "page_start": chunk.page_start,
                },
            )
        )

    await store.upsert_points(points)
    retriever = HybridRetriever(
        vector_store=store,
        embedding_service=embeddings,
        sparse_encoder=sparse_encoder,
    )

    retrieved_by_case: dict[str, list[str]] = {}
    for case in dataset.retrieval_cases:
        hits = await retriever.search_bibliography(
            owner_id=owner_id,
            exam_id=exam_id,
            query_text=case.query,
            context=usage,
            final_limit=6,
        )
        retrieved_by_case[case.id] = [content_by_id[str(hit.point_id)] for hit in hits]

    mean_recall, per_case_hits = compute_deterministic_recall_at_k(
        dataset.retrieval_cases,
        retrieved_by_case,
        k=6,
    )
    assert mean_recall >= THRESHOLD_RETRIEVAL_RECALL_AT_6, f"Per-case hits: {per_case_hits}"
    assert per_case_hits["ret-07-hybrid-rrf-en"] is True


def test_eval_reporting_generates_json_and_markdown_reports(tmp_path: Path) -> None:
    cases = [
        EvalCaseReport(
            case_id="ret-01-art37-caput",
            category="retrieval",
            language="pt-BR",
            passed=True,
            metrics=[
                MetricResult(
                    name="Deterministic Recall@6",
                    score=1.0,
                    threshold=THRESHOLD_RETRIEVAL_RECALL_AT_6,
                    passed=True,
                ),
            ],
        ),
        EvalCaseReport(
            case_id="gen-topic-1.2",
            category="generation",
            language="pt-BR",
            passed=False,
            metrics=[
                MetricResult(
                    name="Citation Faithfulness",
                    score=0.75,
                    threshold=THRESHOLD_CITATION_FAITHFULNESS,
                    passed=False,
                    reason="One distractor explanation cited an unsupported statute.",
                ),
            ],
        ),
    ]
    report = build_suite_report(
        dataset_version="v1",
        prompt_version="gen-v1_critic-v1",
        models={
            "embedding": "openai/text-embedding-3-small",
            "strong": "gemini/gemini-2.5-pro",
            "critic": "gemini/gemini-2.5-pro",
            "judge": "gpt-4o-mini",
        },
        total_cost_usd=Decimal("0.042500"),
        cases=cases,
        generated_at=datetime(2026, 12, 28, 18, 30, 0, tzinfo=UTC),
    )

    assert report.passed is False
    assert report.metric_averages["Deterministic Recall@6"] == 1.0
    assert report.metric_averages["Citation Faithfulness"] == 0.75

    json_path, md_path = write_eval_reports(
        report,
        reports_dir=tmp_path,
        timestamp_slug="20261228T183000Z",
    )
    assert json_path.name == "eval_20261228T183000Z_gen-v1_critic-v1.json"
    assert md_path.name == "eval_20261228T183000Z_gen-v1_critic-v1.md"

    parsed_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed_json["dataset_version"] == "v1"
    assert parsed_json["total_cost_usd"] == "0.042500"
    assert parsed_json["passed"] is False
    assert len(parsed_json["cases"]) == 2

    markdown = render_markdown_summary(report)
    assert md_path.read_text(encoding="utf-8") == markdown
    assert "# Scholia Offline Evaluation Report (FAIL)" in markdown
    assert "## Detailed Failures" in markdown
    assert "$0.042500" in markdown


def test_eval_cost_tracker_enforces_hard_caps() -> None:
    job_id = uuid4()
    tracker = EvalCostTracker(
        daily_cap_usd=Decimal("0.50"),
        job_cap_usd=Decimal("0.20"),
    )
    tracker.enforce_budget(job_id)
    tracker.record_cost(Decimal("0.15"), job_id=job_id)
    assert tracker.check_budget(job_id).allowed is True

    tracker.record_cost(Decimal("0.05"), job_id=job_id)
    assert tracker.check_budget(job_id).allowed is False
    with pytest.raises(BudgetExceededError):
        tracker.enforce_budget(job_id)


def test_eval_dependency_ci_and_docker_isolation_invariants() -> None:
    pyproject = tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    runtime_deps: list[str] = pyproject["project"]["dependencies"]
    dev_deps: list[str] = pyproject["dependency-groups"]["dev"]
    eval_deps: list[str] = pyproject["dependency-groups"]["eval"]

    assert not any("deepeval" in dep.lower() for dep in runtime_deps)
    assert not any("deepeval" in dep.lower() for dep in dev_deps)
    assert any("deepeval" in dep.lower() for dep in eval_deps)

    testpaths: list[str] = pyproject["tool"]["pytest"]["ini_options"]["testpaths"]
    assert testpaths == ["tests"]

    dockerfile = (BACKEND_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "--no-dev" in dockerfile
    assert "--group eval" not in dockerfile
    assert "deepeval" not in dockerfile.lower()

    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "backend/evals/reports/" in gitignore
