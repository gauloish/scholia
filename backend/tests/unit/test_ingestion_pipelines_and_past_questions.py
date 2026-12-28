from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from qdrant_client import QdrantClient
from tests.fakes.embeddings import FakeEmbeddingService
from tests.fakes.llm import FakeLLMGateway
from tests.fakes.storage import InMemoryStorageService

from scholia.ai.agents.past_question_extractor import (
    ExtractedOptionDraft,
    ExtractedPastQuestionDraft,
    ExtractedQuestionBatchOutput,
    PastQuestionExtractorAgent,
)
from scholia.ai.agents.syllabus_extractor import (
    SyllabusExtractorAgent,
    SyllabusNodeDraft,
    SyllabusTreeOutput,
)
from scholia.ai.embeddings.protocol import UsageContext
from scholia.ai.prompts.loader import load_prompt
from scholia.ai.retrieval.qdrant_store import QdrantVectorStore
from scholia.core.config import Settings
from scholia.core.dependencies import get_past_question_service
from scholia.db.base import JobType, utc_now
from scholia.db.models.document import PastQuestion
from scholia.db.models.exam import Exam, SyllabusTopic
from scholia.db.session import get_db_session
from scholia.main import create_app
from scholia.modules.ingestion.chunkers.answer_key_parser import (
    detect_trailing_answer_key,
    parse_answer_key_text,
)
from scholia.modules.ingestion.chunkers.bibliography_chunker import (
    ChunkingConfig,
    chunk_bibliography_document,
    count_tokens,
)
from scholia.modules.ingestion.chunkers.past_exam_segmenter import (
    SegmentedQuestion,
    extract_syllabus_window,
    segment_past_exam_pages,
)
from scholia.modules.ingestion.parsers.hybrid_pdf_parser import HybridDocumentParser
from scholia.modules.ingestion.parsers.protocol import ParsedDocument, ParsedPage
from scholia.modules.ingestion.pipelines.common import (
    build_topic_path_map,
    cosine_similarity,
)
from scholia.modules.ingestion.pipelines.handlers import (
    _flatten_syllabus_nodes,
)
from scholia.modules.past_questions.schemas import PastQuestionUpdate
from scholia.modules.past_questions.service import PastQuestionService
from scholia.worker import build_default_handlers

# ---------------------------------------------------------------------------
# Bibliography Chunker (Structure-Aware, Overlap, Tables/LaTeX, Chapter Bounds)
# ---------------------------------------------------------------------------


def test_bibliography_chunker_respects_token_limits_chapters_and_atomic_blocks() -> None:
    para = (
        "O principio da legalidade administrativa impoe que o agente publico somente "
        "pode agir quando houver autorizacao legal expressa no ordenamento juridico. "
        "A administracao publica direta e indireta de qualquer dos Poderes da Uniao "
        "obedecera aos principios de legalidade, impessoalidade, moralidade, "
        "publicidade e eficiencia previstos no Art. 37 da Constituicao Federal. "
    )
    table_block = (
        "| Principio | Fundamento | Efeito |\n"
        "| --- | --- | --- |\n"
        "| Legalidade | Art. 37 caput | Vinculacao estrita a lei |\n"
        "| Eficiencia | EC 19/1998 | Qualidade do servico publico |"
    )
    latex_block = "$$\n\\text{Nota}_{\\text{liq}} = \\max\\left(0,\\; A - E \\cdot p\\right)\n$$"

    page_1_md = (
        "# Capitulo 1: Principios\n\n"
        "## 1.1 Legalidade\n\n"
        + "\n\n".join([para * 3 for _ in range(4)])
        + "\n\n"
        + table_block
        + "\n\n"
        + latex_block
    )
    page_2_md = (
        "# Capitulo 2: Atos Administrativos\n\n"
        "## 2.1 Atributos\n\n"
        "A presuncao de legitimidade e veracidade garante que os atos administrativos "
        "nascem com presuncao relativa de conformidade com a lei ate prova em contrario. " * 6
    )

    parsed = ParsedDocument(
        total_pages=2,
        toc=[
            (1, "Capitulo 1: Principios", 1),
            (2, "1.1 Legalidade", 1),
            (1, "Capitulo 2: Atos Administrativos", 2),
        ],
        pages=[
            ParsedPage(page_number=1, markdown=page_1_md),
            ParsedPage(page_number=2, markdown=page_2_md),
        ],
    )

    config = ChunkingConfig(
        target_min_tokens=150,
        target_max_tokens=280,
        hard_min_tokens=40,
        hard_max_tokens=360,
        overlap_min_tokens=30,
        overlap_max_tokens=50,
    )
    chunks = chunk_bibliography_document(
        parsed,
        work_title="Manual de Direito Administrativo",
        author="Maria Sylvia",
        config=config,
    )

    assert len(chunks) >= 3
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert all(c.work_title == "Manual de Direito Administrativo" for c in chunks)
    assert all(c.author == "Maria Sylvia" for c in chunks)
    assert all(c.token_count <= config.hard_max_tokens for c in chunks)

    # Atomic table and display LaTeX block must stay whole inside a single chunk each
    assert any(table_block in c.content for c in chunks)
    assert any(latex_block in c.content for c in chunks)

    # Chapter boundary: Capitulo 2 chunks must NOT carry overlap text from Capitulo 1
    cap2_chunks = [c for c in chunks if c.chapter == "Capitulo 2: Atos Administrativos"]
    assert cap2_chunks
    assert all("Legalidade" not in c.content for c in cap2_chunks)
    assert all(c.page_start == 2 and c.page_end == 2 for c in cap2_chunks)

    # Empty document yields []
    empty_doc = ParsedDocument(
        total_pages=1, toc=[], pages=[ParsedPage(page_number=1, markdown="")]
    )
    assert chunk_bibliography_document(empty_doc, work_title="Vazio") == []
    assert count_tokens("") == 0


def test_bibliography_chunker_splits_oversized_single_paragraph_and_merges_tiny_tail() -> None:
    huge_sentence = " ".join(f"palavra{i}" for i in range(250)) + "."
    parsed = ParsedDocument(
        total_pages=1,
        toc=[],
        pages=[
            ParsedPage(
                page_number=1,
                markdown=f"# Cap 1\n\n{huge_sentence}\n\nConclusao curta final.",
            )
        ],
    )
    cfg = ChunkingConfig(
        target_min_tokens=60,
        target_max_tokens=120,
        hard_min_tokens=30,
        hard_max_tokens=160,
        overlap_min_tokens=15,
        overlap_max_tokens=25,
    )
    chunks = chunk_bibliography_document(parsed, work_title="Livro", config=cfg)
    assert len(chunks) >= 2
    assert all(c.token_count <= cfg.hard_max_tokens for c in chunks)
    assert "Conclusao curta final." in chunks[-1].content


# ---------------------------------------------------------------------------
# AnswerKeyParser & Past Exam Segmenter & Syllabus Window
# ---------------------------------------------------------------------------


def test_answer_key_parser_multiple_choice_true_false_annulled_and_tables() -> None:
    # 1. Multiple choice with C and E preserved as letters (not coerced to TRUE/FALSE)
    mc_csv = "1,A\n2,B\n3,C\n4,D\n5,E\n6,X\n7,ANULADA\n8,*"
    mc_parsed = parse_answer_key_text(mc_csv)
    assert mc_parsed == {
        "1": "A",
        "2": "B",
        "3": "C",
        "4": "D",
        "5": "E",
        "6": None,
        "7": None,
        "8": None,
    }

    # 2. Cebraspe True/False auto-detection (only C, E, X)
    cebraspe_text = "01 - C | 02 - E | 03 - C | 04 - X | 05 - E"
    tf_parsed = parse_answer_key_text(cebraspe_text)
    assert tf_parsed == {
        "1": "TRUE",
        "2": "FALSE",
        "3": "TRUE",
        "4": None,
        "5": "FALSE",
    }

    # 3. Explicit CERTO/ERRADO/V/F tokens
    explicit_tf = "Questão 1: CERTO\nQuestão 2: ERRADO\nItem 3: V\nItem 4: F"
    assert parse_answer_key_text(explicit_tf) == {
        "1": "TRUE",
        "2": "FALSE",
        "3": "TRUE",
        "4": "FALSE",
    }

    # 4. Horizontal Markdown table
    md_table = "| 01 | 02 | 03 | 04 |\n| --- | --- | --- | --- |\n| A | C | E | ANULADA |"
    assert parse_answer_key_text(md_table) == {
        "1": "A",
        "2": "C",
        "3": "E",
        "4": None,
    }

    # 5. Trailing answer-key detection from exam booklet
    pages = [
        ParsedPage(page_number=1, markdown="QUESTÃO 1\nEnunciado..."),
        ParsedPage(page_number=2, markdown="GABARITO OFICIAL\n1 - B\n2 - D\n3 - X"),
    ]
    assert detect_trailing_answer_key(pages) == {"1": "B", "2": "D", "3": None}
    assert parse_answer_key_text("") == {}
    assert detect_trailing_answer_key([]) == {}


def test_past_exam_segmenter_shared_passage_propagation_and_syllabus_window() -> None:
    pages = [
        ParsedPage(
            page_number=1,
            markdown=(
                "Texto para as questões 1 a 2:\n"
                "Um servidor público federal praticou ato com desvio de finalidade.\n\n"
                "QUESTÃO 1\nSobre o ato descrito, assinale a correta:\nA) Nulo.\nB) Válido.\n\n"
                "QUESTÃO 2\nAinda sobre o caso, o controle judicial:\nA) Cabe.\nB) Não cabe."
            ),
            extracted_image_keys=["derived/doc/page_1_img_1.png"],
        ),
        ParsedPage(
            page_number=2,
            markdown=(
                "QUESTÃO 3\nQuestão independente de licitações.\nA) Opção A.\nB) Opção B.\n\n"
                "GABARITO\n1 - A\n2 - A\n3 - B"
            ),
        ),
    ]

    segments = segment_past_exam_pages(pages)
    assert [s.question_number for s in segments] == ["1", "2", "3"]
    assert segments[0].shared_passage is not None
    assert "desvio de finalidade" in segments[0].raw_text
    assert segments[1].shared_passage is not None
    assert "desvio de finalidade" in segments[1].raw_text
    assert segments[2].shared_passage is None
    assert "desvio de finalidade" not in segments[2].raw_text
    assert "GABARITO" not in segments[2].raw_text
    assert segments[0].derived_image_keys == ["derived/doc/page_1_img_1.png"]

    # Syllabus window slicing (> 15 pages skips administrative preamble)
    long_notice = [
        ParsedPage(page_number=i, markdown=f"Página administrativa {i} de inscrições e taxas.")
        for i in range(1, 16)
    ] + [
        ParsedPage(
            page_number=16,
            markdown="ANEXO I - CONTEÚDO PROGRAMÁTICO\n1. Direito Constitucional\n2. Direito Civil",
        ),
        ParsedPage(page_number=17, markdown="3. Direito Administrativo"),
    ]
    window = extract_syllabus_window(long_notice)
    assert [p.page_number for p in window] == [16, 17]
    # Explicit page range keeps all pages
    assert len(extract_syllabus_window(long_notice, has_explicit_page_range=True)) == 17


# ---------------------------------------------------------------------------
# Extractor Agents, Prompts, Helpers & Worker Handler Registration
# ---------------------------------------------------------------------------


async def test_extractor_agents_prompts_helpers_and_worker_registration() -> None:
    assert "SyllabusTreeOutput" in load_prompt("v1", "syllabus_extractor")
    assert "ExtractedQuestionBatchOutput" in load_prompt("v1", "past_question_extractor")
    with pytest.raises(FileNotFoundError):
        load_prompt("v1", "nonexistent_prompt")

    gateway = FakeLLMGateway()
    ctx = UsageContext(owner_id=uuid4(), exam_id=uuid4(), job_id=uuid4(), agent_role="test")

    syl_output = SyllabusTreeOutput(
        topics=[
            SyllabusNodeDraft(
                code="1",
                title="Direito Constitucional",
                children=[SyllabusNodeDraft(code="1.1", title="Princípios Fundamentais")],
            )
        ]
    )
    gateway.enqueue_structured(syl_output)
    syl_agent = SyllabusExtractorAgent(gateway)
    pages = [ParsedPage(page_number=1, markdown="1. Direito Constitucional\n1.1 Princípios")]
    resp1, msgs1 = await syl_agent.extract(pages, context=ctx)
    assert resp1.data.topics[0].title == "Direito Constitucional"
    assert resp1.cached is False
    assert len(msgs1) == 2

    # Second call hits cache via deterministic sha256(user_prompt) seed
    resp2, _ = await syl_agent.extract(pages, context=ctx)
    assert resp2.cached is True

    pq_output = ExtractedQuestionBatchOutput(
        questions=[
            ExtractedPastQuestionDraft(
                question_number="1",
                question_type="multiple_choice",
                stem="Sobre o Art. 37 da CF/88, assinale a correta:",
                options=[
                    ExtractedOptionDraft(label="A", text="Legalidade."),
                    ExtractedOptionDraft(label="B", text="Arbitrariedade."),
                ],
                correct_answer="A",
                page_number=1,
            )
        ]
    )
    gateway.enqueue_structured(pq_output)
    pq_agent = PastQuestionExtractorAgent(gateway)
    pq_resp, _ = await pq_agent.extract_batch(
        [SegmentedQuestion(question_number="1", raw_text="QUESTÃO 1...", page_number=1)],
        {"1": "A"},
        context=ctx,
    )
    assert len(pq_resp.data.questions) == 1
    assert pq_resp.data.questions[0].correct_answer == "A"

    # Depth clamping <= 6
    deep_node = SyllabusNodeDraft(title="Level 8")
    for lvl in range(7, -1, -1):
        deep_node = SyllabusNodeDraft(title=f"Level {lvl}", children=[deep_node])
    flattened = _flatten_syllabus_nodes([deep_node], exam_id=uuid4(), source_document_id=uuid4())
    assert max(t.depth for t in flattened) == 6

    # Path map & cosine similarity
    root_id = uuid4()
    child_id = uuid4()
    exam_id = uuid4()
    path_map = build_topic_path_map(
        [
            SyllabusTopic(
                id=root_id, exam_id=exam_id, parent_id=None, code="1", title="Direito", depth=0
            ),
            SyllabusTopic(
                id=child_id,
                exam_id=exam_id,
                parent_id=root_id,
                code="1.1",
                title="Atos",
                description="Atributos",
                depth=1,
            ),
        ]
    )
    assert path_map[child_id] == "1 Direito > 1.1 Atos: Atributos"
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([], []) == 0.0

    # Worker handler registration wires all 5 default handlers when llm_gateway is provided
    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    embedder = FakeEmbeddingService(dimensions=64)
    storage = InMemoryStorageService()
    parser = HybridDocumentParser(settings=Settings(app_env="test"), storage=storage)
    handlers = build_default_handlers(
        vector_store=store,
        embedding_service=embedder,
        storage=storage,
        parser=parser,
        llm_gateway=gateway,
    )
    assert set(handlers.keys()) == {
        JobType.REINDEX_EMBEDDINGS,
        JobType.INGEST_SYLLABUS,
        JobType.INGEST_BIBLIOGRAPHY,
        JobType.INGEST_PAST_EXAM,
        JobType.GENERATE_SIMULATION,
    }


# ---------------------------------------------------------------------------
# Past Questions Curation Router & Service Unit Tests (with :memory: Qdrant)
# ---------------------------------------------------------------------------


async def test_past_questions_router_and_service_unit_curation() -> None:
    owner_id = uuid4()
    exam_id = uuid4()
    doc_id = uuid4()
    topic_id = uuid4()
    q_id = uuid4()
    now = utc_now()

    exam = Exam(id=exam_id, owner_id=owner_id, name="Exame", created_at=now, updated_at=now)
    question = PastQuestion(
        id=q_id,
        exam_id=exam_id,
        document_id=doc_id,
        question_number="1",
        question_type="multiple_choice",
        stem="Enunciado original completo sobre direito administrativo.",
        options_json=[{"label": "A", "text": "Correta"}, {"label": "B", "text": "Errada"}],
        correct_answer="A",
        board="FGV",
        exam_year=2025,
        page_number=1,
        has_visual_dependency=False,
        derived_image_keys=[],
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    topics_for_q: list[UUID] = [topic_id]

    class _FakeExamRepo:
        async def get_by_id(self, _s: Any, *, owner_id: Any, exam_id: Any) -> Exam | None:
            return exam if exam_id == exam.id else None

    class _FakeDocRepo:
        async def find_missing_topic_ids(
            self, _s: Any, *, exam_id: Any, topic_ids: list[UUID]
        ) -> list[UUID]:
            return [t for t in topic_ids if t != topic_id]

    class _FakePQRepo:
        def __init__(self) -> None:
            self.items: dict[UUID, PastQuestion] = {q_id: question}

        async def list_questions(
            self, _s: Any, **_kw: Any
        ) -> tuple[list[PastQuestion], dict[UUID, list[UUID]], int]:
            vals = list(self.items.values())
            return vals, {q_id: list(topics_for_q)}, len(vals)

        async def get_question(
            self, _s: Any, *, exam_id: Any, question_id: UUID
        ) -> tuple[PastQuestion, list[UUID]] | None:
            item = self.items.get(question_id)
            return (item, list(topics_for_q)) if item is not None else None

        async def update_question(
            self,
            _s: Any,
            *,
            question: PastQuestion,
            data: PastQuestionUpdate,
            existing_topic_ids: list[UUID],
        ) -> tuple[PastQuestion, list[UUID]]:
            if "is_active" in data.model_fields_set and data.is_active is not None:
                question.is_active = data.is_active
            if "stem" in data.model_fields_set and data.stem is not None:
                question.stem = data.stem
            if "topic_ids" in data.model_fields_set and data.topic_ids is not None:
                topics_for_q[:] = data.topic_ids
            return question, list(topics_for_q)

        async def delete_question(self, _s: Any, *, question: PastQuestion) -> None:
            self.items.pop(question.id, None)

    class _DummySession:
        async def commit(self) -> None:
            return None

    async def _dummy_db() -> AsyncIterator[_DummySession]:
        yield _DummySession()

    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    await store.ensure_collection(dimensions=64)
    embedder = FakeEmbeddingService(dimensions=64)

    service = PastQuestionService(
        past_question_repository=_FakePQRepo(),  # type: ignore[arg-type]
        exam_repository=_FakeExamRepo(),  # type: ignore[arg-type]
        document_repository=_FakeDocRepo(),  # type: ignore[arg-type]
        vector_store=store,
        embedding_service=embedder,
    )
    settings = Settings(app_env="test", default_local_user_id=owner_id)
    app = create_app(settings, enable_db=False, vector_store=store, embedding_service=embedder)
    app.dependency_overrides[get_past_question_service] = lambda: service
    app.dependency_overrides[get_db_session] = _dummy_db

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res_list = await client.get(f"/api/v1/exams/{exam_id}/past-questions")
        assert res_list.status_code == 200
        assert res_list.json()["total"] == 1

        res_get = await client.get(f"/api/v1/exams/{exam_id}/past-questions/{q_id}")
        assert res_get.status_code == 200
        assert res_get.json()["correct_answer"] == "A"

        # Toggle is_active -> update_payload
        res_patch_toggle = await client.patch(
            f"/api/v1/exams/{exam_id}/past-questions/{q_id}",
            json={"is_active": False},
        )
        assert res_patch_toggle.status_code == 200
        assert res_patch_toggle.json()["is_active"] is False

        # Edit stem -> re-embed & upsert
        res_patch_stem = await client.patch(
            f"/api/v1/exams/{exam_id}/past-questions/{q_id}",
            json={"stem": "Enunciado revisado sobre responsabilidade civil objetiva."},
        )
        assert res_patch_stem.status_code == 200
        assert "revisado" in res_patch_stem.json()["stem"]

        # Unknown topic -> 404
        res_bad_topic = await client.patch(
            f"/api/v1/exams/{exam_id}/past-questions/{q_id}",
            json={"topic_ids": [str(uuid4())]},
        )
        assert res_bad_topic.status_code == 404

        # Delete -> 204
        res_del = await client.delete(f"/api/v1/exams/{exam_id}/past-questions/{q_id}")
        assert res_del.status_code == 204
        res_missing = await client.get(f"/api/v1/exams/{exam_id}/past-questions/{q_id}")
        assert res_missing.status_code == 404


async def test_all_three_ingestion_handlers_unit_with_fakes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scholia.db.base import DocType, DocumentStatus, JobStatus
    from scholia.db.models.document import Document, StoredFile
    from scholia.db.models.operations import Job
    from scholia.modules.ingestion.pipelines import common as common_mod
    from scholia.modules.ingestion.pipelines import handlers as handlers_mod

    owner_id = uuid4()
    exam_id = uuid4()
    now = utc_now()
    storage = InMemoryStorageService()
    store = QdrantVectorStore(client=QdrantClient(":memory:"))
    await store.ensure_collection(dimensions=64)
    embedder = FakeEmbeddingService(dimensions=64)
    gateway = FakeLLMGateway()
    settings = Settings(app_env="test", default_local_user_id=owner_id, embedding_dimensions=64)
    parser = HybridDocumentParser(settings=settings, storage=storage, llm_gateway=gateway)

    syl_blob_info = await storage.put_blob(
        b"# Conteudo\n1. Direito Administrativo\n1.1 Responsabilidade Civil Objetiva",
        "text/markdown",
    )
    bib_blob_info = await storage.put_blob(
        (
            b"# Cap 1: Responsabilidade Civil\n\n"
            b"Direito Administrativo Responsabilidade Civil Objetiva Art. 37 paragrafo 6."
        ),
        "text/markdown",
    )
    pq_blob_info = await storage.put_blob(
        (
            b"QUESTAO 1\nSobre o Art. 37 da CF/88:\nA) Legalidade.\nB) Arbitrio.\n\n"
            b"GABARITO\n1 - A\n"
        ),
        "text/markdown",
    )

    docs_by_id: dict[UUID, tuple[Document, StoredFile]] = {}
    blobs_by_id: dict[UUID, StoredFile] = {}
    topics_store: list[SyllabusTopic] = []

    def _register_doc(doc_type: DocType, blob_info: Any, filename: str) -> UUID:
        blob_id = uuid4()
        sf = StoredFile(
            id=blob_id,
            sha256=blob_info.sha256,
            storage_key=blob_info.storage_key,
            mime_type="text/markdown",
            size_bytes=blob_info.size_bytes,
            created_at=now,
        )
        doc_id = uuid4()
        doc = Document(
            id=doc_id,
            owner_id=owner_id,
            exam_id=exam_id,
            stored_file_id=blob_id,
            doc_type=doc_type.value,
            sha256=blob_info.sha256,
            original_filename=filename,
            work_title="Manual de Direito",
            author="Autor",
            board="FGV",
            exam_year=2025,
            default_topic_ids=[],
            status=DocumentStatus.PENDING.value,
            vlm_pages_used=0,
            created_at=now,
            updated_at=now,
        )
        blobs_by_id[blob_id] = sf
        docs_by_id[doc_id] = (doc, sf)
        return doc_id

    syl_doc_id = _register_doc(DocType.SYLLABUS, syl_blob_info, "edital.md")
    bib_doc_id = _register_doc(DocType.BIBLIOGRAPHY, bib_blob_info, "manual.md")
    pq_doc_id = _register_doc(DocType.PAST_EXAM, pq_blob_info, "prova.md")

    class _FakeScalarResult:
        def __init__(self, items: list[Any]) -> None:
            self._items = items

        def all(self) -> list[Any]:
            return list(self._items)

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get(self, model: Any, obj_id: UUID) -> Any:
            if model is Document:
                pair = docs_by_id.get(obj_id)
                return pair[0] if pair is not None else None
            if model is StoredFile:
                return blobs_by_id.get(obj_id)
            return None

        async def scalar(self, _stmt: Any) -> Any:
            return None

        async def scalars(self, _stmt: Any) -> _FakeScalarResult:
            return _FakeScalarResult(topics_store)

        async def execute(self, _stmt: Any) -> Any:
            return None

        def add(self, obj: Any) -> None:
            if isinstance(obj, SyllabusTopic):
                topics_store.append(obj)

        def add_all(self, objs: list[Any]) -> None:
            for obj in objs:
                self.add(obj)

        async def flush(self) -> None:
            return None

        async def commit(self) -> None:
            return None

    class _FakeSessionFactory:
        def __call__(self) -> _FakeSession:
            return _FakeSession()

    async def _fake_load_doc(
        _session: Any, *, owner_id: UUID, document_id: UUID
    ) -> tuple[Document, StoredFile]:
        return docs_by_id[document_id]

    monkeypatch.setattr(handlers_mod, "load_document_and_blob", _fake_load_doc)
    monkeypatch.setattr(common_mod, "load_document_and_blob", _fake_load_doc)

    class _FakeTraceRepo:
        async def record_trace(self, _s: Any, **_kw: Any) -> Any:
            return None

    class _FakeJobCtx:
        def __init__(self, job_type: JobType, doc_id: UUID) -> None:
            self.job = Job(
                id=uuid4(),
                owner_id=owner_id,
                exam_id=exam_id,
                job_type=job_type.value,
                status=JobStatus.PROCESSING.value,
                payload_json={"document_id": str(doc_id), "allow_vlm_fallback": False},
                created_at=now,
                updated_at=now,
            )
            self.settings = settings
            self.session_factory = _FakeSessionFactory()
            self.stages: list[str | None] = []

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
            self.stages.append(stage_code)

    deps = handlers_mod.IngestionDependencies(
        storage=storage,
        parser=parser,
        embedding_service=embedder,
        vector_store=store,
        llm_gateway=gateway,
        trace_repository=_FakeTraceRepo(),  # type: ignore[arg-type]
    )

    # 1. Syllabus handler
    gateway.enqueue_structured(
        SyllabusTreeOutput(
            topics=[
                SyllabusNodeDraft(
                    code="1",
                    title="Direito Administrativo",
                    children=[
                        SyllabusNodeDraft(
                            code="1.1",
                            title="Responsabilidade Civil Objetiva",
                            description="Art. 37 paragrafo 6",
                        )
                    ],
                )
            ]
        )
    )
    syl_handler = handlers_mod.build_ingest_syllabus_handler(deps)
    syl_res = await syl_handler(_FakeJobCtx(JobType.INGEST_SYLLABUS, syl_doc_id))  # type: ignore[arg-type]
    assert syl_res is not None
    assert syl_res["topics_created"] == 2

    # 2. Bibliography handler (exercises auto-topic linking via Qdrant + cosine similarity)
    bib_handler = handlers_mod.build_ingest_bibliography_handler(deps)
    bib_res = await bib_handler(_FakeJobCtx(JobType.INGEST_BIBLIOGRAPHY, bib_doc_id))  # type: ignore[arg-type]
    assert bib_res is not None
    assert bib_res["chunks_created"] >= 1

    # 3. Past exam handler (exercises trailing GABARITO + batch normalization + 1:1 indexing)
    gateway.enqueue_structured(
        ExtractedQuestionBatchOutput(
            questions=[
                ExtractedPastQuestionDraft(
                    question_number="1",
                    question_type="multiple_choice",
                    stem="Sobre o Art. 37 da CF/88, assinale a correta:",
                    options=[
                        ExtractedOptionDraft(label="A", text="Legalidade."),
                        ExtractedOptionDraft(label="B", text="Arbitrio."),
                    ],
                    correct_answer="B",
                    page_number=1,
                )
            ]
        )
    )
    pq_handler = handlers_mod.build_ingest_past_exam_handler(deps)
    pq_res = await pq_handler(_FakeJobCtx(JobType.INGEST_PAST_EXAM, pq_doc_id))  # type: ignore[arg-type]
    assert pq_res is not None
    assert pq_res["questions_created"] == 1
    assert pq_res["answer_key_entries"] == 1
