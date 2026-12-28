from __future__ import annotations

import math
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient
from tests.fakes.embeddings import FakeEmbeddingService

from scholia.ai.embeddings.guard import EmbeddingConfigStatus
from scholia.ai.embeddings.litellm_embeddings import LiteLLMEmbeddingService
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.embeddings.reindex import (
    build_chunk_vector_point,
    build_past_question_vector_point,
    build_syllabus_vector_point,
    format_past_question_text,
    format_syllabus_topic_text,
)
from scholia.ai.embeddings.sparse_bm25 import (
    SparseBM25Encoder,
    hash_term_to_bucket,
    tokenize_lexical,
)
from scholia.ai.llm.budget import BudgetGuard
from scholia.ai.retrieval.protocol import HybridSearchQuery, VectorPoint
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.ai.retrieval.retriever import HybridRetriever, apply_page_diversity
from scholia.core.config import Settings
from scholia.core.errors import BudgetExceededError
from scholia.db.base import JobType
from scholia.db.models.document import DocumentChunk, PastQuestion
from scholia.db.models.exam import SyllabusTopic
from scholia.worker import build_default_handlers


class _FakeSession:
    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def commit(self) -> None:
        return None


class _FakeSessionFactory:
    def __call__(self) -> _FakeSession:
        return _FakeSession()


class _FakeBudgetGuard(BudgetGuard):
    def __init__(self, *, should_block: bool = False) -> None:
        super().__init__(daily_cap_usd=Decimal("5.00"), job_cap_usd=Decimal("1.00"))
        self.should_block = should_block
        self.recorded: list[dict[str, Any]] = []

    async def enforce_budget(self, session: Any, *, owner_id: Any, job_id: Any = None) -> None:
        if self.should_block:
            raise BudgetExceededError("Daily budget cap reached.")

    async def record_usage(self, session: Any, **kwargs: Any) -> Any:
        self.recorded.append(kwargs)
        return None


# ---------------------------------------------------------------------------
# Sparse BM25 Encoder & Tokenization
# ---------------------------------------------------------------------------


def test_sparse_bm25_preserves_legal_and_technical_compound_tokens() -> None:
    text = "Conforme o Art. 37, § 6º, inciso IV da CF/88, LC 101/2000 e RFC 9457."
    tokens = tokenize_lexical(text)

    assert "art_37" in tokens
    assert "par_6" in tokens
    assert "inc_iv" in tokens
    assert "cf_88" in tokens
    assert "lc_101_2000" in tokens
    assert "rfc_9457" in tokens
    # Stopwords removed
    assert "de" not in tokens
    assert "da" not in tokens
    assert "e" not in tokens


def test_sparse_bm25_accent_folding_determinism_and_empty_inputs() -> None:
    encoder = SparseBM25Encoder()

    vec_accented = encoder.encode_document("Administração Pública e Responsabilidade Civil")
    vec_plain = encoder.encode_document("administracao publica responsabilidade civil")
    assert vec_accented == vec_plain
    assert vec_accented.indices == sorted(set(vec_accented.indices))
    assert len(vec_accented.indices) == len(vec_accented.values)
    assert all(w > 0.0 for w in vec_accented.values)

    empty = encoder.encode_document("   a de da do the and   ")
    assert empty.indices == []
    assert empty.values == []

    empty_query = encoder.encode_query("")
    assert empty_query.indices == []
    assert empty_query.values == []

    assert hash_term_to_bucket("art_37") == hash_term_to_bucket("art_37")
    assert 0 <= hash_term_to_bucket("art_37") < 2_000_000


def test_sparse_bm25_query_vs_document_length_normalization() -> None:
    encoder = SparseBM25Encoder(avg_len=10.0)
    short_doc = encoder.encode_document("direito constitucional")
    long_doc = encoder.encode_document(
        "direito constitucional " + " ".join(f"termo{i}" for i in range(40))
    )
    query_vec = encoder.encode_query("direito")

    bucket = hash_term_to_bucket("direito")
    short_weight = short_doc.values[short_doc.indices.index(bucket)]
    long_weight = long_doc.values[long_doc.indices.index(bucket)]
    query_weight = query_vec.values[query_vec.indices.index(bucket)]

    assert short_weight > long_weight > 0.0
    assert query_weight > 0.0


# ---------------------------------------------------------------------------
# FakeEmbeddingService & LiteLLMEmbeddingService
# ---------------------------------------------------------------------------


async def test_fake_embedding_service_unit_norm_and_semantic_affinity() -> None:
    embedder = FakeEmbeddingService(dimensions=64)
    ctx = UsageContext(owner_id=uuid4(), exam_id=None, job_id=None, agent_role="embedding")

    vectors = await embedder.embed_texts(
        [
            "Responsabilidade civil objetiva do Estado no Art. 37",
            "Responsabilidade civil objetiva do Estado",
            "Algoritmos de ordenação quicksort mergesort complexidade",
        ],
        context=ctx,
    )
    assert len(vectors) == 3
    for vec in vectors:
        assert len(vec) == 64
        norm = math.sqrt(sum(v * v for v in vec))
        assert math.isclose(norm, 1.0, rel_tol=1e-5)

    sim_related = sum(a * b for a, b in zip(vectors[0], vectors[1], strict=True))
    sim_unrelated = sum(a * b for a, b in zip(vectors[0], vectors[2], strict=True))
    assert sim_related > sim_unrelated
    assert embedder.call_count == 1

    assert await embedder.embed_texts([], context=ctx) == []


async def test_litellm_embedding_service_batches_records_usage_and_retries() -> None:
    settings = Settings(
        app_env="test",
        embedding_model="openai/text-embedding-3-small",
        embedding_dimensions=64,
        embedding_batch_size=2,
        llm_max_retries=2,
    )
    budget = _FakeBudgetGuard()
    calls: list[list[str]] = []
    attempts = {"count": 0}

    class _TransientRateLimit(Exception):
        status_code = 429

    async def _fake_aembedding(**kwargs: Any) -> dict[str, Any]:
        batch: list[str] = kwargs["input"]
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise _TransientRateLimit("rate limited")
        calls.append(batch)
        # Return out-of-order indices to verify sorting by index
        return {
            "data": [
                {"index": idx, "embedding": [float(idx + 1)] * 64}
                for idx in reversed(range(len(batch)))
            ],
            "usage": {"prompt_tokens": len(batch) * 10},
        }

    service = LiteLLMEmbeddingService(
        settings=settings,
        session_factory=_FakeSessionFactory(),  # type: ignore[arg-type]
        budget_guard=budget,
        embedding_fn=_fake_aembedding,
        cost_fn=lambda **_kw: 0.00042,
        retry_base_delay_seconds=0.0,
        retry_jitter_max_seconds=0.0,
    )
    ctx = UsageContext(owner_id=uuid4(), exam_id=uuid4(), job_id=uuid4(), agent_role="embedding")

    vectors = await service.embed_texts(["a", "b", "c", "d", "e"], context=ctx)

    assert len(vectors) == 5
    assert calls == [["a", "b"], ["c", "d"], ["e"]]
    assert vectors[0] == [1.0] * 64
    assert vectors[1] == [2.0] * 64
    assert len(budget.recorded) == 3
    assert all(entry["tier"] == "embedding" for entry in budget.recorded)
    assert budget.recorded[0]["prompt_tokens"] == 20
    assert budget.recorded[0]["estimated_cost_usd"] == Decimal("0.000420")

    query_vec = await service.embed_query("hello", context=ctx)
    assert len(query_vec) == 64
    assert await service.embed_texts([], context=ctx) == []


async def test_litellm_embedding_service_budget_block_dimension_error_and_cost_fallback() -> None:
    settings = Settings(
        app_env="test",
        embedding_model="gemini/gemini-embedding-001",
        embedding_dimensions=64,
        embedding_batch_size=4,
    )
    ctx = UsageContext(owner_id=uuid4(), exam_id=None, job_id=None, agent_role="embedding")

    blocked_service = LiteLLMEmbeddingService(
        settings=settings,
        session_factory=_FakeSessionFactory(),  # type: ignore[arg-type]
        budget_guard=_FakeBudgetGuard(should_block=True),
        embedding_fn=lambda **_kw: pytest.fail("Should not call provider when budget exceeded"),
    )
    with pytest.raises(BudgetExceededError):
        await blocked_service.embed_texts(["blocked"], context=ctx)

    async def _bad_dim_aembedding(**_kwargs: Any) -> dict[str, Any]:
        return {"data": [{"index": 0, "embedding": [0.1, 0.2]}], "usage": {"total_tokens": 5}}

    bad_dim_service = LiteLLMEmbeddingService(
        settings=settings,
        session_factory=_FakeSessionFactory(),  # type: ignore[arg-type]
        budget_guard=_FakeBudgetGuard(),
        embedding_fn=_bad_dim_aembedding,
    )
    with pytest.raises(ValueError, match="dimension mismatch"):
        await bad_dim_service.embed_texts(["bad dim"], context=ctx)

    async def _ok_aembedding(**_kwargs: Any) -> dict[str, Any]:
        return {
            "data": [{"index": 0, "embedding": [0.1] * 64}],
            "usage": {"total_tokens": 7},
        }

    def _broken_cost(**_kwargs: Any) -> float:
        raise RuntimeError("unknown model")

    budget = _FakeBudgetGuard()
    fallback_service = LiteLLMEmbeddingService(
        settings=settings,
        session_factory=_FakeSessionFactory(),  # type: ignore[arg-type]
        budget_guard=budget,
        embedding_fn=_ok_aembedding,
        cost_fn=_broken_cost,
    )
    res = await fallback_service.embed_texts(["ok"], context=ctx)
    assert len(res) == 1
    assert budget.recorded[0]["estimated_cost_usd"] == Decimal("0.000000")
    assert budget.recorded[0]["prompt_tokens"] == 7


# ---------------------------------------------------------------------------
# QdrantVectorStore (:memory:) — Hybrid RRF, Tenant Isolation & Mutations
# ---------------------------------------------------------------------------


async def test_qdrant_store_hybrid_rrf_lexical_precision_and_tenant_isolation() -> None:
    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    encoder = SparseBM25Encoder()
    await store.ensure_collection(dimensions=16)
    # Idempotent ensure_collection
    await store.ensure_collection(dimensions=16)
    assert await store.health_check() is True

    with pytest.raises(ValueError, match="does not match expected dimensions"):
        await store.ensure_collection(dimensions=32)

    owner_a = uuid4()
    owner_b = uuid4()
    exam_a = uuid4()
    exam_b = uuid4()
    doc_1 = uuid4()
    doc_2 = uuid4()
    topic_1 = uuid4()
    topic_2 = uuid4()

    # Identical dense vector isolates BM25 sparse + RRF lexical precision.
    neutral_dense = [1.0 / math.sqrt(16)] * 16

    p_generic = uuid4()
    p_exact_law = uuid4()
    p_other_exam = uuid4()
    p_other_owner = uuid4()
    p_inactive = uuid4()

    points = [
        VectorPoint(
            point_id=p_generic,
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_document(
                "Noções gerais sobre responsabilidade do Estado e administração pública."
            ),
            payload={
                "owner_id": str(owner_a),
                "exam_id": str(exam_a),
                "doc_type": "bibliography",
                "document_id": str(doc_1),
                "topic_ids": [str(topic_1)],
                "is_active": True,
                "work_title": "Manual Geral",
                "page_start": 10,
            },
        ),
        VectorPoint(
            point_id=p_exact_law,
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_document(
                "Art. 37, § 6º da CF/88 e LC 101/2000 disciplinam responsabilidade objetiva."
            ),
            payload={
                "owner_id": str(owner_a),
                "exam_id": str(exam_a),
                "doc_type": "bibliography",
                "document_id": str(doc_2),
                "topic_ids": [str(topic_1), str(topic_2)],
                "is_active": True,
                "work_title": "Constituição Comentada",
                "page_start": 42,
            },
        ),
        VectorPoint(
            point_id=p_other_exam,
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_document("Art. 37, § 6º em outro exame"),
            payload={
                "owner_id": str(owner_a),
                "exam_id": str(exam_b),
                "doc_type": "bibliography",
                "document_id": str(doc_2),
                "topic_ids": [str(topic_1)],
                "is_active": True,
                "page_start": 1,
            },
        ),
        VectorPoint(
            point_id=p_other_owner,
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_document("Art. 37, § 6º em outro usuário"),
            payload={
                "owner_id": str(owner_b),
                "exam_id": str(exam_a),
                "doc_type": "bibliography",
                "document_id": str(doc_2),
                "topic_ids": [str(topic_1)],
                "is_active": True,
                "page_start": 1,
            },
        ),
        VectorPoint(
            point_id=p_inactive,
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_document("Art. 37, § 6º chunk desativado"),
            payload={
                "owner_id": str(owner_a),
                "exam_id": str(exam_a),
                "doc_type": "bibliography",
                "document_id": str(doc_1),
                "topic_ids": [str(topic_1)],
                "is_active": False,
                "page_start": 99,
            },
        ),
    ]
    await store.upsert_points(points)

    # 1. Exact legal citation must rank #1 via RRF and never leak other owner/exam/inactive points
    hits = await store.hybrid_search(
        HybridSearchQuery(
            owner_id=owner_a,
            exam_id=exam_a,
            doc_type="bibliography",
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_query("Art. 37, § 6º LC 101/2000"),
            topic_ids=[topic_1],
            limit=5,
        )
    )
    assert [hit.point_id for hit in hits] == [p_exact_law, p_generic]

    # 2. Exclude point IDs
    hits_excluded = await store.hybrid_search(
        HybridSearchQuery(
            owner_id=owner_a,
            exam_id=exam_a,
            doc_type="bibliography",
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_query("Art. 37, § 6º"),
            exclude_point_ids=[p_exact_law],
            limit=5,
        )
    )
    assert [hit.point_id for hit in hits_excluded] == [p_generic]

    # 3. Stopword-only query falls back to dense-only without error
    hits_dense_fallback = await store.hybrid_search(
        HybridSearchQuery(
            owner_id=owner_a,
            exam_id=exam_a,
            doc_type="bibliography",
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_query("de da do"),
            limit=5,
        )
    )
    assert {hit.point_id for hit in hits_dense_fallback} == {p_generic, p_exact_law}

    # 4. Payload patch updates metadata and active status
    await store.update_payload([p_exact_law], {"work_title": "Obra Atualizada", "is_active": False})
    hits_after_deactivate = await store.hybrid_search(
        HybridSearchQuery(
            owner_id=owner_a,
            exam_id=exam_a,
            doc_type="bibliography",
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_query("Art. 37"),
            limit=5,
        )
    )
    assert [hit.point_id for hit in hits_after_deactivate] == [p_generic]

    # 5. delete_by_document purges only doc_1
    await store.delete_by_document(owner_a, exam_a, doc_1)
    hits_all_active_false = await store.hybrid_search(
        HybridSearchQuery(
            owner_id=owner_a,
            exam_id=exam_a,
            doc_type="bibliography",
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_query("Art. 37"),
            only_active=False,
            limit=10,
        )
    )
    assert [hit.point_id for hit in hits_all_active_false] == [p_exact_law]
    assert hits_all_active_false[0].payload["work_title"] == "Obra Atualizada"

    # 6. delete_by_exam purges exam_a while leaving exam_b intact
    await store.delete_by_exam(owner_a, exam_a)
    hits_exam_a = await store.hybrid_search(
        HybridSearchQuery(
            owner_id=owner_a,
            exam_id=exam_a,
            doc_type="bibliography",
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_query("Art. 37"),
            only_active=False,
            limit=10,
        )
    )
    assert hits_exam_a == []

    hits_exam_b = await store.hybrid_search(
        HybridSearchQuery(
            owner_id=owner_a,
            exam_id=exam_b,
            doc_type="bibliography",
            dense_vector=neutral_dense,
            sparse_vector=encoder.encode_query("Art. 37"),
            limit=10,
        )
    )
    assert [hit.point_id for hit in hits_exam_b] == [p_other_exam]

    # 7. recreate_collection switches dimensions cleanly
    await store.recreate_collection(dimensions=32)
    await store.ensure_collection(dimensions=32)


# ---------------------------------------------------------------------------
# HybridRetriever — Page Diversity, Subtree Expansion & Past-Exam Fallback
# ---------------------------------------------------------------------------


async def test_hybrid_retriever_page_diversity_subtree_expansion_and_past_exam_fallback() -> None:
    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    embedder = FakeEmbeddingService(dimensions=32)
    encoder = SparseBM25Encoder()
    retriever = HybridRetriever(
        vector_store=store,
        embedding_service=embedder,
        sparse_encoder=encoder,
    )
    await store.ensure_collection(dimensions=32)

    owner_id = uuid4()
    exam_id = uuid4()
    doc_id = uuid4()
    parent_topic = uuid4()
    child_topic = uuid4()
    other_topic = uuid4()
    ctx = UsageContext(owner_id=owner_id, exam_id=exam_id, job_id=None, agent_role="retriever")

    # Index 5 chunks on page 1 and 4 chunks on page 2 under child_topic
    bib_points: list[VectorPoint] = []
    for i in range(5):
        text = f"Direito administrativo licitações contratos públicos página um trecho {i}"
        bib_points.append(
            VectorPoint(
                point_id=uuid4(),
                dense_vector=await embedder.embed_query(text, context=ctx),
                sparse_vector=encoder.encode_document(text),
                payload={
                    "owner_id": str(owner_id),
                    "exam_id": str(exam_id),
                    "doc_type": "bibliography",
                    "document_id": str(doc_id),
                    "topic_ids": [str(child_topic)],
                    "is_active": True,
                    "page_start": 1,
                },
            )
        )
    for i in range(4):
        text = f"Direito administrativo licitações contratos públicos página dois trecho {i}"
        bib_points.append(
            VectorPoint(
                point_id=uuid4(),
                dense_vector=await embedder.embed_query(text, context=ctx),
                sparse_vector=encoder.encode_document(text),
                payload={
                    "owner_id": str(owner_id),
                    "exam_id": str(exam_id),
                    "doc_type": "bibliography",
                    "document_id": str(doc_id),
                    "topic_ids": [str(child_topic)],
                    "is_active": True,
                    "page_start": 2,
                },
            )
        )

    # Index 1 past question with visual dependency (must be excluded),
    # 1 without answer key (must be excluded), and 1 valid under other_topic (fallback target).
    pq_visual = uuid4()
    pq_no_key = uuid4()
    pq_valid_fallback = uuid4()
    pq_text = "Questão sobre licitações e contratos administrativos Lei 14133"
    pq_vec = await embedder.embed_query(pq_text, context=ctx)
    pq_points = [
        VectorPoint(
            point_id=pq_visual,
            dense_vector=pq_vec,
            sparse_vector=encoder.encode_document(pq_text),
            payload={
                "owner_id": str(owner_id),
                "exam_id": str(exam_id),
                "doc_type": "past_exam",
                "document_id": str(doc_id),
                "topic_ids": [str(parent_topic)],
                "is_active": True,
                "has_visual_dependency": True,
                "has_correct_answer": True,
            },
        ),
        VectorPoint(
            point_id=pq_no_key,
            dense_vector=pq_vec,
            sparse_vector=encoder.encode_document(pq_text),
            payload={
                "owner_id": str(owner_id),
                "exam_id": str(exam_id),
                "doc_type": "past_exam",
                "document_id": str(doc_id),
                "topic_ids": [str(parent_topic)],
                "is_active": True,
                "has_visual_dependency": False,
                "has_correct_answer": False,
            },
        ),
        VectorPoint(
            point_id=pq_valid_fallback,
            dense_vector=pq_vec,
            sparse_vector=encoder.encode_document(pq_text),
            payload={
                "owner_id": str(owner_id),
                "exam_id": str(exam_id),
                "doc_type": "past_exam",
                "document_id": str(doc_id),
                "topic_ids": [str(other_topic)],
                "is_active": True,
                "has_visual_dependency": False,
                "has_correct_answer": True,
            },
        ),
    ]
    await store.upsert_points([*bib_points, *pq_points])

    # Parent topic has 0 direct chunks -> must expand into child_topic and enforce max 3 per page!
    selected = await retriever.search_bibliography(
        owner_id=owner_id,
        exam_id=exam_id,
        query_text="Direito administrativo licitações contratos públicos",
        context=ctx,
        topic_ids=[parent_topic],
        descendant_topic_ids=[child_topic],
        candidate_limit=12,
        final_limit=6,
        max_per_page=3,
    )
    assert len(selected) == 6
    page_1_hits = [p for p in selected if p.payload["page_start"] == 1]
    page_2_hits = [p for p in selected if p.payload["page_start"] == 2]
    assert len(page_1_hits) == 3
    assert len(page_2_hits) == 3

    # Past exam search on parent_topic skips visual & keyless questions and falls back exam-wide
    few_shot = await retriever.search_past_questions(
        owner_id=owner_id,
        exam_id=exam_id,
        query_text=pq_text,
        context=ctx,
        topic_ids=[parent_topic],
        limit=3,
    )
    assert [p.point_id for p in few_shot] == [pq_valid_fallback]

    # Validation edge cases on apply_page_diversity
    assert apply_page_diversity(selected, limit=0) == []
    with pytest.raises(ValueError, match="max_per_page"):
        apply_page_diversity(selected, max_per_page=0)
    with pytest.raises(ValueError, match="limit"):
        apply_page_diversity(selected, limit=-1)


def test_reindex_helpers_guard_meta_and_worker_default_handlers() -> None:
    encoder = SparseBM25Encoder()
    owner_id = uuid4()
    exam_id = uuid4()
    doc_id = uuid4()
    topic_id = uuid4()

    topic = SyllabusTopic(
        id=topic_id,
        exam_id=exam_id,
        code="1.1",
        title="Princípios",
        description="Legalidade e impessoalidade",
        order_index=0,
        depth=0,
        source_document_id=doc_id,
    )
    assert format_syllabus_topic_text(code="1.1", title="Princípios", description="Desc") == (
        "1.1 - Princípios\nDesc"
    )
    assert format_syllabus_topic_text(code=None, title="Princípios", description=None) == (
        "Princípios"
    )
    topic_point = build_syllabus_vector_point(
        owner_id=owner_id,
        topic=topic,
        dense_vector=[0.1, 0.2],
        sparse_encoder=encoder,
    )
    assert topic_point.point_id == topic_id
    assert topic_point.payload["doc_type"] == "syllabus"
    assert topic_point.payload["document_id"] == str(doc_id)

    chunk = DocumentChunk(
        id=uuid4(),
        exam_id=exam_id,
        document_id=doc_id,
        chunk_index=0,
        content="Art. 37 caput",
        content_hash="a" * 64,
        token_count=4,
        work_title="Manual",
        page_start=5,
        is_active=True,
    )
    chunk_point = build_chunk_vector_point(
        owner_id=owner_id,
        chunk=chunk,
        topic_ids=[topic_id],
        dense_vector=[0.1, 0.2],
        sparse_encoder=encoder,
    )
    assert chunk_point.payload["topic_ids"] == [str(topic_id)]

    pq = PastQuestion(
        id=uuid4(),
        exam_id=exam_id,
        document_id=doc_id,
        question_type="multiple_choice",
        stem="Sobre o Art. 37:",
        options_json=[{"label": "A", "text": "Correta"}, {"label": "B", "text": "Errada"}],
        correct_answer="A",
        board="FGV",
        exam_year=2025,
        page_number=3,
        has_visual_dependency=False,
        is_active=True,
    )
    pq_text = format_past_question_text(stem=pq.stem, options_json=pq.options_json)
    assert "A) Correta" in pq_text
    pq_point = build_past_question_vector_point(
        owner_id=owner_id,
        question=pq,
        topic_ids=[topic_id],
        dense_vector=[0.1, 0.2],
        sparse_encoder=encoder,
    )
    assert pq_point.payload["has_correct_answer"] is True

    status_obj = EmbeddingConfigStatus(
        aligned=False,
        initialized=True,
        configured_model="gemini/gemini-embedding-001",
        configured_dimensions=768,
        configured_collection="scholia_knowledge",
        stored_model="openai/text-embedding-3-small",
        stored_dimensions=1536,
        stored_collection="scholia_knowledge",
    )
    meta = status_obj.mismatch_meta()
    assert meta["configured"]["embedding_dimensions"] == 768
    assert meta["persisted"]["embedding_dimensions"] == 1536

    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    embedder = FakeEmbeddingService(dimensions=16)
    handlers = build_default_handlers(vector_store=store, embedding_service=embedder)
    assert JobType.REINDEX_EMBEDDINGS in handlers
    assert build_default_handlers() == {}


async def test_qdrant_store_edge_cases_and_health_endpoints() -> None:
    from httpx import ASGITransport, AsyncClient

    from scholia.main import create_app

    with pytest.raises(ValueError, match="client"):
        QdrantVectorStore()

    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    with pytest.raises(ValueError, match="positive"):
        await store.ensure_collection(0)

    # Operations on non-existent collection are safe no-ops
    await store.delete_by_document(uuid4(), uuid4(), uuid4())
    await store.delete_by_point_ids([uuid4()])
    await store.update_payload([uuid4()], {"is_active": False})
    await store.upsert_points([])
    assert (
        await store.hybrid_search(
            HybridSearchQuery(
                owner_id=uuid4(),
                exam_id=uuid4(),
                doc_type="syllabus",
                dense_vector=[0.1] * 16,
                sparse_vector=SparseBM25Encoder().encode_query("direito"),
            )
        )
        == []
    )

    # Delete specific point IDs after upsert + search_syllabus_topics
    await store.ensure_collection(dimensions=64)
    embedder = FakeEmbeddingService(dimensions=64)
    retriever = HybridRetriever(vector_store=store, embedding_service=embedder)
    owner_id = uuid4()
    exam_id = uuid4()
    topic_a = uuid4()
    topic_b = uuid4()
    ctx = UsageContext(owner_id=owner_id, exam_id=exam_id, job_id=None, agent_role="embedding")
    await store.upsert_points(
        [
            VectorPoint(
                point_id=topic_a,
                dense_vector=await embedder.embed_query("Direito Tributário", context=ctx),
                sparse_vector=SparseBM25Encoder().encode_document("Direito Tributário"),
                payload={
                    "owner_id": str(owner_id),
                    "exam_id": str(exam_id),
                    "doc_type": "syllabus",
                    "is_active": True,
                },
            ),
            VectorPoint(
                point_id=topic_b,
                dense_vector=await embedder.embed_query("Direito Penal", context=ctx),
                sparse_vector=SparseBM25Encoder().encode_document("Direito Penal"),
                payload={
                    "owner_id": str(owner_id),
                    "exam_id": str(exam_id),
                    "doc_type": "syllabus",
                    "is_active": True,
                },
            ),
        ]
    )
    hits = await retriever.search_syllabus_topics(
        owner_id=owner_id,
        exam_id=exam_id,
        query_text="Direito Tributário",
        context=ctx,
        limit=2,
    )
    assert hits[0].point_id == topic_a

    await store.delete_by_point_ids([topic_a])
    hits_after = await retriever.search_syllabus_topics(
        owner_id=owner_id,
        exam_id=exam_id,
        query_text="Direito Tributário",
        context=ctx,
        limit=2,
    )
    assert [h.point_id for h in hits_after] == [topic_b]

    # Health endpoint with healthy and unhealthy Qdrant store
    app_ok = create_app(Settings(app_env="test"), enable_db=False, vector_store=store)
    async with AsyncClient(
        transport=ASGITransport(app=app_ok), base_url="http://testserver"
    ) as client:
        res = await client.get("/api/v1/health")
        assert res.status_code == 200
        assert res.json()["status"] == "ok"
        assert res.json()["checks"]["qdrant"] == "ok"

    class _BrokenClient:
        def get_collections(self) -> Any:
            raise RuntimeError("qdrant down")

    broken_store = QdrantVectorStore(client=_BrokenClient())  # type: ignore[arg-type]
    assert await broken_store.health_check() is False

    app_bad = create_app(Settings(app_env="test"), enable_db=False, vector_store=broken_store)
    async with AsyncClient(
        transport=ASGITransport(app=app_bad), base_url="http://testserver"
    ) as client:
        res = await client.get("/api/v1/health")
        assert res.status_code == 200
        assert res.json()["status"] == "degraded"
        assert res.json()["checks"]["qdrant"] == "error"


async def test_reindex_handler_unit_rebuilds_collection_and_syncs_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scholia.ai.embeddings import reindex as reindex_mod
    from scholia.ai.embeddings.guard import EmbeddingConfigGuard
    from scholia.db.base import JobStatus, utc_now
    from scholia.db.models.operations import Job

    owner_id = uuid4()
    exam_id = uuid4()
    doc_id = uuid4()
    topic_id = uuid4()
    chunk_id = uuid4()
    pq_id = uuid4()

    topic = SyllabusTopic(
        id=topic_id,
        exam_id=exam_id,
        code="1",
        title="Direito Constitucional",
        description="Princípios fundamentais",
        order_index=0,
        depth=0,
    )
    chunk = DocumentChunk(
        id=chunk_id,
        exam_id=exam_id,
        document_id=doc_id,
        chunk_index=0,
        content="Art. 37 caput e § 6º da CF/88.",
        content_hash="b" * 64,
        token_count=8,
        work_title="Manual Constitucional",
        page_start=1,
        is_active=True,
    )
    pq = PastQuestion(
        id=pq_id,
        exam_id=exam_id,
        document_id=doc_id,
        question_type="multiple_choice",
        stem="Sobre o Art. 37:",
        options_json=[{"label": "A", "text": "Legalidade"}],
        correct_answer="A",
        board="CESPE",
        exam_year=2024,
        page_number=2,
        has_visual_dependency=False,
        is_active=True,
    )

    async def _fake_snapshot(_session: Any) -> reindex_mod._ReindexSnapshot:
        return reindex_mod._ReindexSnapshot(
            topics=[(owner_id, topic)],
            chunks=[(owner_id, chunk, [topic_id])],
            past_questions=[(owner_id, pq, [topic_id])],
        )

    monkeypatch.setattr(reindex_mod, "_load_reindex_snapshot", _fake_snapshot)

    synced: list[str] = []

    class _FakeGuard(EmbeddingConfigGuard):
        async def sync_config(self, session: Any, settings: Settings) -> Any:
            synced.append(f"{settings.embedding_model}:{settings.embedding_dimensions}")
            return None

    class _FakeJobContext:
        def __init__(self, settings: Settings) -> None:
            now = utc_now()
            self.job = Job(
                id=uuid4(),
                owner_id=owner_id,
                exam_id=None,
                job_type=JobType.REINDEX_EMBEDDINGS.value,
                status=JobStatus.PROCESSING.value,
                created_at=now,
                updated_at=now,
            )
            self.settings = settings
            self.session_factory = _FakeSessionFactory()
            self.progress_events: list[tuple[int, int, str | None]] = []

        async def check_cancelled(self) -> None:
            return None

        async def report_progress(
            self,
            *,
            current: int,
            total: int,
            stage_code: str | None = None,
            stage_message: str | None = None,
        ) -> None:
            self.progress_events.append((current, total, stage_code))

    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    embedder = FakeEmbeddingService(model_name="gemini/gemini-embedding-001", dimensions=64)
    settings = Settings(
        app_env="test",
        embedding_model="gemini/gemini-embedding-001",
        embedding_dimensions=64,
        embedding_batch_size=1,
    )
    handler = reindex_mod.build_reindex_embeddings_handler(
        vector_store=store,
        embedding_service=embedder,
        embedding_guard=_FakeGuard(),
    )
    ctx = _FakeJobContext(settings)
    result = await handler(ctx)  # type: ignore[arg-type]

    assert result is not None
    assert result["total_points_indexed"] == 3
    assert result["syllabus_topics_indexed"] == 1
    assert result["document_chunks_indexed"] == 1
    assert result["past_questions_indexed"] == 1
    assert synced == ["gemini/gemini-embedding-001:64"]
    assert ctx.progress_events[-1] == (3, 3, "completed")

    retriever = HybridRetriever(vector_store=store, embedding_service=embedder)
    usage = UsageContext(owner_id=owner_id, exam_id=exam_id, job_id=None, agent_role="retriever")
    bib = await retriever.search_bibliography(
        owner_id=owner_id,
        exam_id=exam_id,
        query_text="Art. 37 § 6º",
        context=usage,
        topic_ids=[topic_id],
    )
    assert [h.point_id for h in bib] == [chunk_id]


async def test_embedding_guard_unit_status_and_domain_service_vector_hooks() -> None:
    from pydantic import SecretStr
    from tests.fakes.storage import InMemoryStorageService

    from scholia.ai.embeddings.guard import EmbeddingConfigGuard
    from scholia.core.errors import EmbeddingConfigMismatchError
    from scholia.db.base import DocType, utc_now
    from scholia.db.models.document import Document, StoredFile
    from scholia.db.models.exam import Exam
    from scholia.db.models.operations import SystemEmbeddingConfig
    from scholia.modules.documents.schemas import DocumentUpdate
    from scholia.modules.documents.service import DocumentService
    from scholia.modules.exams.service import ExamService
    from scholia.modules.syllabus.schemas import SyllabusTopicCreate, SyllabusTopicUpdate
    from scholia.modules.syllabus.service import SyllabusService

    settings = Settings(
        app_env="test",
        embedding_model="openai/text-embedding-3-small",
        embedding_dimensions=64,
        openai_api_key=SecretStr("sk-test-openai"),
        gemini_api_key=SecretStr("gem-test"),
        anthropic_api_key=SecretStr("ant-test"),
    )
    # Verify provider API key resolution across all prefixes
    for model_name, expected_key in (
        ("openai/text-embedding-3-small", "sk-test-openai"),
        ("gemini/gemini-embedding-001", "gem-test"),
        ("anthropic/custom-embed", "ant-test"),
        ("local/unknown", None),
    ):
        svc = LiteLLMEmbeddingService(
            settings=settings.model_copy(update={"embedding_model": model_name}),
            session_factory=_FakeSessionFactory(),  # type: ignore[arg-type]
        )
        assert svc._resolve_api_key() == expected_key

    # EmbeddingConfigGuard unit tests (missing, aligned, mismatched)
    class _ScalarSession:
        def __init__(self, row: SystemEmbeddingConfig | None) -> None:
            self._row = row

        async def scalar(self, _stmt: Any) -> SystemEmbeddingConfig | None:
            return self._row

        async def commit(self) -> None:
            return None

        async def flush(self) -> None:
            return None

    guard = EmbeddingConfigGuard()
    uninit = await guard.get_status(_ScalarSession(None), settings)  # type: ignore[arg-type]
    assert uninit.aligned is True
    assert uninit.initialized is False
    await guard.assert_aligned(_ScalarSession(None), settings)  # type: ignore[arg-type]

    aligned_row = SystemEmbeddingConfig(
        id=1,
        embedding_model="openai/text-embedding-3-small",
        embedding_dimensions=64,
        qdrant_collection_name=settings.qdrant_collection_name,
    )
    aligned = await guard.get_status(
        _ScalarSession(aligned_row),  # type: ignore[arg-type]
        settings,
    )
    assert aligned.aligned is True

    mismatched_row = SystemEmbeddingConfig(
        id=1,
        embedding_model="gemini/gemini-embedding-001",
        embedding_dimensions=128,
        qdrant_collection_name=settings.qdrant_collection_name,
    )
    with pytest.raises(EmbeddingConfigMismatchError):
        await guard.assert_aligned(
            _ScalarSession(mismatched_row),  # type: ignore[arg-type]
            settings,
        )

    # SyllabusService + ExamService + DocumentService vector sync/purge hooks with :memory: Qdrant
    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    await store.ensure_collection(dimensions=64)
    embedder = FakeEmbeddingService(dimensions=64)
    owner_id = uuid4()
    exam_id = uuid4()
    now = utc_now()
    exam_obj = Exam(id=exam_id, owner_id=owner_id, name="Exame", created_at=now, updated_at=now)

    class _StubExamRepo:
        async def get_by_id(self, _s: Any, *, owner_id: Any, exam_id: Any) -> Exam:
            return exam_obj

        async def delete_exam(self, _s: Any, *, exam: Exam) -> None:
            return None

    parent_id = uuid4()
    child_id = uuid4()
    topics_store: dict[Any, SyllabusTopic] = {}

    class _StubSyllabusRepo:
        async def get_topic(self, _s: Any, *, exam_id: Any, topic_id: Any) -> SyllabusTopic | None:
            return topics_store.get(topic_id)

        async def next_sibling_order_index(self, _s: Any, *, exam_id: Any, parent_id: Any) -> int:
            return 0

        async def create_topic(self, _s: Any, **kwargs: Any) -> SyllabusTopic:
            tid = parent_id if kwargs["parent_id"] is None else child_id
            node = SyllabusTopic(id=tid, created_at=now, updated_at=now, **kwargs)
            topics_store[tid] = node
            return node

        async def list_topics_for_exam(
            self, _s: Any, *, exam_id: Any, for_update: bool = False
        ) -> list[SyllabusTopic]:
            return list(topics_store.values())

        async def delete_topic(self, _s: Any, *, topic: SyllabusTopic) -> None:
            topics_store.pop(topic.id, None)

    syl_service = SyllabusService(
        syllabus_repository=_StubSyllabusRepo(),  # type: ignore[arg-type]
        exam_repository=_StubExamRepo(),  # type: ignore[arg-type]
        vector_store=store,
        embedding_service=embedder,
    )
    dummy_session = _ScalarSession(aligned_row)
    await syl_service.create_topic(
        dummy_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
        data=SyllabusTopicCreate(code="1", title="Direito Administrativo"),
    )
    await syl_service.create_topic(
        dummy_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
        data=SyllabusTopicCreate(parent_id=parent_id, code="1.1", title="Atos"),
    )
    await syl_service.update_topic(
        dummy_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
        topic_id=parent_id,
        data=SyllabusTopicUpdate(title="Direito Administrativo Atualizado"),
    )
    await syl_service.delete_topic(
        dummy_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
        topic_id=parent_id,
    )

    # DocumentService update_document payload sync + delete_document vector purge
    doc_id = uuid4()
    chunk_id = uuid4()
    pq_id = uuid4()
    blob = StoredFile(
        id=uuid4(),
        sha256="a" * 64,
        storage_key="blobs/aa/aa",
        mime_type="application/pdf",
        size_bytes=123,
        created_at=now,
    )
    doc = Document(
        id=doc_id,
        owner_id=owner_id,
        exam_id=exam_id,
        stored_file_id=blob.id,
        doc_type=DocType.BIBLIOGRAPHY.value,
        sha256=blob.sha256,
        original_filename="manual.pdf",
        work_title="Original",
        default_topic_ids=[],
        vlm_pages_used=0,
        status="ready",
        created_at=now,
        updated_at=now,
    )

    class _StubDocRepo:
        async def get_document(self, _s: Any, **_kw: Any) -> tuple[Document, StoredFile]:
            return doc, blob

        async def update_document(
            self, _s: Any, *, document: Document, data: DocumentUpdate
        ) -> Document:
            if data.work_title is not None:
                document.work_title = data.work_title
            if data.board is not None:
                document.board = data.board
            if data.exam_year is not None:
                document.exam_year = data.exam_year
            return document

        async def list_document_point_ids(
            self, _s: Any, *, document_id: Any
        ) -> tuple[list[Any], list[Any]]:
            return [chunk_id], [pq_id]

        async def delete_document_and_collect_orphans(
            self, _s: Any, *, document: Document
        ) -> list[str]:
            return []

    doc_service = DocumentService(
        storage=InMemoryStorageService(),
        document_repository=_StubDocRepo(),  # type: ignore[arg-type]
        exam_repository=_StubExamRepo(),  # type: ignore[arg-type]
        vector_store=store,
        embedding_guard=guard,
        settings=settings,
    )
    await doc_service.update_document(
        dummy_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=doc_id,
        data=DocumentUpdate(work_title="Novo Titulo", board="FGV", exam_year=2025),
    )
    await doc_service.delete_document(
        dummy_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
        document_id=doc_id,
    )

    exam_service = ExamService(
        repository=_StubExamRepo(),  # type: ignore[arg-type]
        storage=InMemoryStorageService(),
        vector_store=store,
    )
    await exam_service.delete_exam(
        dummy_session,  # type: ignore[arg-type]
        owner_id=owner_id,
        exam_id=exam_id,
    )
