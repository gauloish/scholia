"""Async worker handlers for ``ingest_syllabus``, ``ingest_bibliography``, and ``ingest_past_exam``.

Implements the 3 specialized ingestion pipelines specified in
``docs/specs/05-ingestion-and-rag.md`` (Section 3) strictly behind the 5 canonical
``typing.Protocol`` boundaries defined in ``docs/specs/02-system-architecture.md``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select

from scholia.ai.agents.past_question_extractor import (
    PAST_QUESTION_EXTRACTOR_PROMPT_VERSION,
    PAST_QUESTION_EXTRACTOR_ROLE,
    PastQuestionExtractorAgent,
)
from scholia.ai.agents.syllabus_extractor import (
    SYLLABUS_EXTRACTOR_PROMPT_VERSION,
    SYLLABUS_EXTRACTOR_ROLE,
    SyllabusExtractorAgent,
    SyllabusNodeDraft,
)
from scholia.ai.embeddings.protocol import EmbeddingService, UsageContext
from scholia.ai.embeddings.reindex import (
    build_chunk_vector_point,
    build_past_question_vector_point,
    format_past_question_text,
)
from scholia.ai.embeddings.sparse_bm25 import SparseBM25Encoder
from scholia.ai.llm.protocol import LLMGateway
from scholia.ai.llm.traces import AgentTraceRecord, AgentTraceRepository
from scholia.ai.retrieval.protocol import VectorPoint, VectorStore
from scholia.core.storage.protocol import StorageService
from scholia.db.base import DocumentStatus, TraceStatus
from scholia.db.models.document import (
    ChunkTopic,
    Document,
    DocumentChunk,
    PastQuestion,
    PastQuestionTopic,
    StoredFile,
)
from scholia.db.models.exam import SyllabusTopic
from scholia.modules.ingestion.chunkers.answer_key_parser import (
    detect_trailing_answer_key,
    parse_answer_key_text,
)
from scholia.modules.ingestion.chunkers.bibliography_chunker import (
    chunk_bibliography_document,
)
from scholia.modules.ingestion.chunkers.past_exam_segmenter import (
    SegmentedQuestion,
    extract_syllabus_window,
    segment_past_exam_pages,
)
from scholia.modules.ingestion.parsers.protocol import DocumentParser, ParseOptions
from scholia.modules.ingestion.pipelines.common import (
    build_topic_path_map,
    encode_sparse_batch,
    load_document_and_blob,
    mark_document_status,
    resolve_topic_links_for_items,
)
from scholia.modules.jobs.errors import JobCancelledError, JobExecutionError
from scholia.modules.jobs.runner import JobContext, JobHandler
from scholia.modules.syllabus.schemas import MAX_TOPIC_DEPTH

PAST_EXAM_EXTRACTOR_BATCH_SIZE = 8


@dataclass(frozen=True, slots=True)
class IngestionDependencies:
    """Protocol-only dependency container shared across all three ingestion worker handlers.

    Attributes:
        storage (StorageService): CAS object storage boundary for reading source blobs.
        parser (DocumentParser): Hybrid PDF/Markdown/text parser.
        embedding_service (EmbeddingService): Dense embedding provider.
        vector_store (VectorStore): Hybrid Qdrant vector store boundary.
        llm_gateway (LLMGateway): LLM gateway for structured extraction agents.
        sparse_encoder (SparseBM25Encoder): Deterministic BM25 sparse lexical encoder.
        trace_repository (AgentTraceRepository): Repository persisting ``agent_execution_traces``.
    """

    storage: StorageService
    parser: DocumentParser
    embedding_service: EmbeddingService
    vector_store: VectorStore
    llm_gateway: LLMGateway
    sparse_encoder: SparseBM25Encoder = field(default_factory=SparseBM25Encoder)
    trace_repository: AgentTraceRepository = field(default_factory=AgentTraceRepository)


def _extract_document_id_and_vlm_flag(ctx: JobContext) -> tuple[UUID, bool]:
    """Read and validate ``document_id`` and ``allow_vlm_fallback`` from ``job.payload_json``."""
    raw_doc_id = ctx.job.payload_json.get("document_id")
    if not raw_doc_id:
        raise JobExecutionError(
            "invalid_job_payload",
            f"Job '{ctx.job.id}' is missing required 'document_id' in payload_json.",
            retryable=False,
        )
    try:
        document_id = UUID(str(raw_doc_id))
    except ValueError as exc:
        raise JobExecutionError(
            "invalid_job_payload",
            f"Job '{ctx.job.id}' has invalid 'document_id' UUID '{raw_doc_id}'.",
            retryable=False,
        ) from exc
    allow_vlm = bool(ctx.job.payload_json.get("allow_vlm_fallback", True))
    return document_id, allow_vlm


def _flatten_syllabus_nodes(
    nodes: Sequence[SyllabusNodeDraft],
    *,
    exam_id: UUID,
    source_document_id: UUID,
    parent_id: UUID | None = None,
    depth: int = 0,
    start_order_index: int = 0,
) -> list[SyllabusTopic]:
    """Recursively convert ``SyllabusNodeDraft`` trees into ``SyllabusTopic`` ORM rows.

    Enforces the ``depth <= MAX_TOPIC_DEPTH`` (``6``) relational constraint by clamping
    excessively nested subtopics under the deepest legal ancestor.
    """
    rows: list[SyllabusTopic] = []
    for offset, node in enumerate(nodes):
        topic_id = uuid4()
        effective_depth = min(depth, MAX_TOPIC_DEPTH)
        rows.append(
            SyllabusTopic(
                id=topic_id,
                exam_id=exam_id,
                parent_id=parent_id,
                code=node.code.strip() if node.code and node.code.strip() else None,
                title=node.title.strip()[:300],
                description=(
                    node.description.strip()
                    if node.description and node.description.strip()
                    else None
                ),
                order_index=start_order_index + offset,
                depth=effective_depth,
                source_document_id=source_document_id,
            )
        )
        if node.children:
            next_parent = topic_id if depth < MAX_TOPIC_DEPTH else parent_id
            next_depth = depth + 1 if depth < MAX_TOPIC_DEPTH else MAX_TOPIC_DEPTH
            rows.extend(
                _flatten_syllabus_nodes(
                    node.children,
                    exam_id=exam_id,
                    source_document_id=source_document_id,
                    parent_id=next_parent,
                    depth=next_depth,
                    start_order_index=0,
                )
            )
    return rows


def build_ingest_syllabus_handler(deps: IngestionDependencies) -> JobHandler:
    """Create the ``ingest_syllabus`` worker handler (Pipeline 1).

    Args:
        deps (IngestionDependencies): Abstract protocol dependencies.

    Returns:
        JobHandler: Async handler processing ``JobType.INGEST_SYLLABUS`` jobs.
    """
    agent = SyllabusExtractorAgent(deps.llm_gateway)

    async def handle_ingest_syllabus(ctx: JobContext) -> dict[str, Any]:
        """Parse notice, extract hierarchical syllabus tree, persist to Postgres, and index."""
        document_id, allow_vlm = _extract_document_id_and_vlm_flag(ctx)
        await ctx.check_cancelled()

        async with ctx.session_factory() as session:
            document, stored_file = await load_document_and_blob(
                session,
                owner_id=ctx.job.owner_id,
                document_id=document_id,
            )
            exam_id = document.exam_id
            page_start = document.page_range_start
            page_end = document.page_range_end
            storage_key = stored_file.storage_key
            mime_type = stored_file.mime_type

        await mark_document_status(
            ctx.session_factory,
            document_id=document_id,
            status=DocumentStatus.PROCESSING,
        )

        try:
            await ctx.report_progress(
                current=1,
                total=4,
                stage_code="parsing_document",
                stage_message="Extraindo páginas e tabelas do edital.",
            )
            vision_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role="vision_parser",
                prompt_version="v1",
            )
            async with deps.storage.open_local_path(storage_key) as local_path:
                parsed = await deps.parser.parse(
                    local_path,
                    mime_type,
                    document_id,
                    ParseOptions(
                        page_start=page_start,
                        page_end=page_end,
                        allow_vlm_fallback=allow_vlm,
                        max_vlm_pages=ctx.settings.max_vlm_pages_per_doc,
                        extract_images=False,
                        prefer_dense_tables=True,
                        usage_context=vision_ctx,
                    ),
                )

            await ctx.check_cancelled()
            selected_pages = extract_syllabus_window(
                parsed.pages,
                has_explicit_page_range=(page_start is not None or page_end is not None),
            )
            if not any(page.markdown.strip() for page in selected_pages):
                raise JobExecutionError(
                    "empty_document_text",
                    "No extractable text was found in the selected syllabus page range.",
                    retryable=False,
                )

            await ctx.report_progress(
                current=2,
                total=4,
                stage_code="extracting_syllabus",
                stage_message="Extraindo árvore hierárquica de tópicos do edital.",
            )
            llm_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role=SYLLABUS_EXTRACTOR_ROLE,
                prompt_version=SYLLABUS_EXTRACTOR_PROMPT_VERSION,
            )
            llm_response, raw_messages = await agent.extract(selected_pages, context=llm_ctx)

            await ctx.check_cancelled()
            await ctx.report_progress(
                current=3,
                total=4,
                stage_code="indexing_syllabus",
                stage_message="Persistindo tópicos no banco e vetorizando no Qdrant.",
            )

            trace_id = uuid4()
            async with ctx.session_factory() as session:
                await deps.trace_repository.record_trace(
                    session,
                    record=AgentTraceRecord(
                        owner_id=ctx.job.owner_id,
                        exam_id=exam_id,
                        job_id=ctx.job.id,
                        trace_id=trace_id,
                        step_index=0,
                        agent_role=SYLLABUS_EXTRACTOR_ROLE,
                        prompt_version=SYLLABUS_EXTRACTOR_PROMPT_VERSION,
                        model=llm_response.model_used,
                        latency_ms=llm_response.latency_ms,
                        status=TraceStatus.SUCCESS,
                        structured_output_json=llm_response.data.model_dump(mode="json"),
                        raw_prompt_messages=raw_messages,
                    ),
                    store_full_prompts=ctx.settings.trace_store_full_prompts,
                )

                # Clear previous topics sourced from this document (idempotent reprocess)
                previous_ids = list(
                    (
                        await session.scalars(
                            select(SyllabusTopic.id).where(
                                SyllabusTopic.exam_id == exam_id,
                                SyllabusTopic.source_document_id == document_id,
                            )
                        )
                    ).all()
                )
                if previous_ids:
                    await session.execute(
                        delete(SyllabusTopic).where(
                            SyllabusTopic.exam_id == exam_id,
                            SyllabusTopic.source_document_id == document_id,
                        )
                    )
                    await session.flush()

                max_root_order: int | None = await session.scalar(
                    select(func.max(SyllabusTopic.order_index)).where(
                        SyllabusTopic.exam_id == exam_id,
                        SyllabusTopic.parent_id.is_(None),
                    )
                )
                next_root_order = 0 if max_root_order is None else int(max_root_order) + 1

                topic_rows = _flatten_syllabus_nodes(
                    llm_response.data.topics,
                    exam_id=exam_id,
                    source_document_id=document_id,
                    start_order_index=next_root_order,
                )
                session.add_all(topic_rows)
                await session.flush()

                doc_row = await session.get(Document, document_id)
                if doc_row is not None:
                    doc_row.total_pages = parsed.total_pages
                    doc_row.vlm_pages_used = parsed.vlm_pages_used
                    doc_row.status = DocumentStatus.READY.value
                    doc_row.error_message = None
                await session.commit()

            # Vectorize canonical hierarchical paths and upsert to Qdrant
            if previous_ids:
                await deps.vector_store.delete_by_point_ids(previous_ids)

            path_map = build_topic_path_map(topic_rows)
            texts = [path_map[topic.id] for topic in topic_rows]
            embed_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role="embedding",
            )
            dense_vectors = await deps.embedding_service.embed_texts(texts, context=embed_ctx)
            sparse_vectors = encode_sparse_batch(texts, deps.sparse_encoder)
            points = [
                VectorPoint(
                    point_id=topic.id,
                    dense_vector=dense_vec,
                    sparse_vector=sparse_vec,
                    payload={
                        "owner_id": str(ctx.job.owner_id),
                        "exam_id": str(exam_id),
                        "doc_type": "syllabus",
                        "document_id": str(document_id),
                        "is_active": True,
                        "title": topic.title,
                        "code": topic.code,
                    },
                )
                for topic, dense_vec, sparse_vec in zip(
                    topic_rows,
                    dense_vectors,
                    sparse_vectors,
                    strict=True,
                )
            ]
            await deps.vector_store.upsert_points(points)

            await ctx.report_progress(
                current=4,
                total=4,
                stage_code="completed",
                stage_message=f"Ementa extraída com {len(topic_rows)} tópicos indexados.",
            )
            return {
                "document_id": str(document_id),
                "total_pages": parsed.total_pages,
                "vlm_pages_used": parsed.vlm_pages_used,
                "skipped_vlm_pages": parsed.skipped_vlm_pages,
                "topics_created": len(topic_rows),
            }
        except JobCancelledError:
            raise
        except Exception as exc:
            await mark_document_status(
                ctx.session_factory,
                document_id=document_id,
                status=DocumentStatus.FAILED,
                error_message=str(exc),
            )
            raise

    return handle_ingest_syllabus


def build_ingest_bibliography_handler(deps: IngestionDependencies) -> JobHandler:
    """Create the ``ingest_bibliography`` worker handler (Pipeline 2).

    Args:
        deps (IngestionDependencies): Abstract protocol dependencies.

    Returns:
        JobHandler: Async handler processing ``JobType.INGEST_BIBLIOGRAPHY`` jobs.
    """

    async def handle_ingest_bibliography(ctx: JobContext) -> dict[str, Any]:
        """Parse bibliography, chunk structure-aware, auto-link topics, and dual-index."""
        document_id, allow_vlm = _extract_document_id_and_vlm_flag(ctx)
        await ctx.check_cancelled()

        async with ctx.session_factory() as session:
            document, stored_file = await load_document_and_blob(
                session,
                owner_id=ctx.job.owner_id,
                document_id=document_id,
            )
            exam_id = document.exam_id
            page_start = document.page_range_start
            page_end = document.page_range_end
            work_title = document.work_title or Path(document.original_filename).stem
            author = document.author
            default_topic_ids = list(document.default_topic_ids or [])
            storage_key = stored_file.storage_key
            mime_type = stored_file.mime_type

        await mark_document_status(
            ctx.session_factory,
            document_id=document_id,
            status=DocumentStatus.PROCESSING,
        )

        try:
            await ctx.report_progress(
                current=1,
                total=4,
                stage_code="parsing_document",
                stage_message="Extraindo texto estruturado e capítulos da bibliografia.",
            )
            vision_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role="vision_parser",
                prompt_version="v1",
            )
            async with deps.storage.open_local_path(storage_key) as local_path:
                parsed = await deps.parser.parse(
                    local_path,
                    mime_type,
                    document_id,
                    ParseOptions(
                        page_start=page_start,
                        page_end=page_end,
                        allow_vlm_fallback=allow_vlm,
                        max_vlm_pages=ctx.settings.max_vlm_pages_per_doc,
                        extract_images=False,
                        prefer_dense_tables=False,
                        usage_context=vision_ctx,
                    ),
                )

            await ctx.check_cancelled()
            await ctx.report_progress(
                current=2,
                total=4,
                stage_code="chunking_bibliography",
                stage_message="Segmentando obra em chunks rastreáveis para escólios.",
            )
            chunk_drafts = chunk_bibliography_document(
                parsed,
                work_title=work_title,
                author=author,
            )
            if not chunk_drafts:
                raise JobExecutionError(
                    "empty_document_text",
                    "No extractable bibliographic content was found in the document.",
                    retryable=False,
                )

            await ctx.check_cancelled()
            await ctx.report_progress(
                current=3,
                total=4,
                stage_code="embedding_and_indexing",
                stage_message=f"Gerando embeddings e indexando {len(chunk_drafts)} chunks.",
            )

            embed_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role="embedding",
            )
            chunk_texts = [draft.content for draft in chunk_drafts]
            dense_vectors = await deps.embedding_service.embed_texts(
                chunk_texts,
                context=embed_ctx,
            )
            sparse_vectors = encode_sparse_batch(chunk_texts, deps.sparse_encoder)

            chunk_rows = [
                DocumentChunk(
                    id=uuid4(),
                    exam_id=exam_id,
                    document_id=document_id,
                    chunk_index=draft.chunk_index,
                    content=draft.content,
                    content_hash=draft.content_hash,
                    token_count=draft.token_count,
                    work_title=draft.work_title,
                    author=draft.author,
                    chapter=draft.chapter,
                    section=draft.section,
                    page_start=draft.page_start,
                    page_end=draft.page_end,
                    is_active=True,
                )
                for draft in chunk_drafts
            ]

            await ctx.check_cancelled()
            async with ctx.session_factory() as session:
                await session.execute(
                    delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
                )
                await session.flush()

                session.add_all(chunk_rows)
                await session.flush()

                resolved_links = await resolve_topic_links_for_items(
                    session=session,
                    owner_id=ctx.job.owner_id,
                    exam_id=exam_id,
                    default_topic_ids=default_topic_ids,
                    item_dense_vectors=dense_vectors,
                    item_sparse_vectors=sparse_vectors,
                    embedding_service=deps.embedding_service,
                    vector_store=deps.vector_store,
                    usage_context=embed_ctx,
                )

                topic_links_created = 0
                topic_ids_per_chunk: list[list[UUID]] = []
                for chunk_row, links in zip(chunk_rows, resolved_links, strict=True):
                    tids: list[UUID] = []
                    for topic_id, source, sim_score in links:
                        session.add(
                            ChunkTopic(
                                chunk_id=chunk_row.id,
                                topic_id=topic_id,
                                source=source,
                                similarity_score=sim_score,
                            )
                        )
                        tids.append(topic_id)
                        topic_links_created += 1
                    topic_ids_per_chunk.append(tids)

                doc_row = await session.get(Document, document_id)
                if doc_row is not None:
                    doc_row.total_pages = parsed.total_pages
                    doc_row.vlm_pages_used = parsed.vlm_pages_used
                    doc_row.status = DocumentStatus.READY.value
                    doc_row.error_message = None
                await session.commit()

            await deps.vector_store.delete_by_document(ctx.job.owner_id, exam_id, document_id)
            points = [
                build_chunk_vector_point(
                    owner_id=ctx.job.owner_id,
                    chunk=chunk_row,
                    topic_ids=topic_ids,
                    dense_vector=dense_vec,
                    sparse_encoder=deps.sparse_encoder,
                )
                for chunk_row, topic_ids, dense_vec in zip(
                    chunk_rows,
                    topic_ids_per_chunk,
                    dense_vectors,
                    strict=True,
                )
            ]
            await deps.vector_store.upsert_points(points)

            await ctx.report_progress(
                current=4,
                total=4,
                stage_code="completed",
                stage_message=f"Bibliografia indexada com {len(chunk_rows)} chunks.",
            )
            return {
                "document_id": str(document_id),
                "total_pages": parsed.total_pages,
                "vlm_pages_used": parsed.vlm_pages_used,
                "skipped_vlm_pages": parsed.skipped_vlm_pages,
                "chunks_created": len(chunk_rows),
                "topic_links_created": topic_links_created,
            }
        except JobCancelledError:
            raise
        except Exception as exc:
            await mark_document_status(
                ctx.session_factory,
                document_id=document_id,
                status=DocumentStatus.FAILED,
                error_message=str(exc),
            )
            raise

    return handle_ingest_bibliography


def build_ingest_past_exam_handler(deps: IngestionDependencies) -> JobHandler:
    """Create the ``ingest_past_exam`` worker handler (Pipeline 3, 1 point = 1 question).

    Args:
        deps (IngestionDependencies): Abstract protocol dependencies.

    Returns:
        JobHandler: Async handler processing ``JobType.INGEST_PAST_EXAM`` jobs.
    """
    agent = PastQuestionExtractorAgent(deps.llm_gateway)

    async def handle_ingest_past_exam(ctx: JobContext) -> dict[str, Any]:
        """Parse past exam, resolve answer key, normalize batches, and index 1:1 in Qdrant."""
        document_id, allow_vlm = _extract_document_id_and_vlm_flag(ctx)
        await ctx.check_cancelled()

        async with ctx.session_factory() as session:
            document, stored_file = await load_document_and_blob(
                session,
                owner_id=ctx.job.owner_id,
                document_id=document_id,
            )
            exam_id = document.exam_id
            page_start = document.page_range_start
            page_end = document.page_range_end
            board = document.board
            exam_year = document.exam_year
            default_topic_ids = list(document.default_topic_ids or [])
            answer_key_raw_text = document.answer_key_raw_text
            answer_key_blob: StoredFile | None = None
            if document.answer_key_file_id is not None:
                answer_key_blob = await session.get(StoredFile, document.answer_key_file_id)
            storage_key = stored_file.storage_key
            mime_type = stored_file.mime_type

        await mark_document_status(
            ctx.session_factory,
            document_id=document_id,
            status=DocumentStatus.PROCESSING,
        )

        try:
            await ctx.report_progress(
                current=1,
                total=5,
                stage_code="parsing_document",
                stage_message="Extraindo páginas e figuras da prova antiga.",
            )
            vision_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role="vision_parser",
                prompt_version="v1",
            )
            async with deps.storage.open_local_path(storage_key) as local_path:
                parsed = await deps.parser.parse(
                    local_path,
                    mime_type,
                    document_id,
                    ParseOptions(
                        page_start=page_start,
                        page_end=page_end,
                        allow_vlm_fallback=allow_vlm,
                        max_vlm_pages=ctx.settings.max_vlm_pages_per_doc,
                        extract_images=True,
                        prefer_dense_tables=False,
                        usage_context=vision_ctx,
                    ),
                )

            await ctx.check_cancelled()
            await ctx.report_progress(
                current=2,
                total=5,
                stage_code="parsing_answer_key",
                stage_message="Identificando gabarito oficial e segmentando questões.",
            )

            # Answer key priority: (1) attached file, (2) raw pasted text, (3) booklet tail.
            answer_key: dict[str, str | None] = {}
            if answer_key_blob is not None:
                async with deps.storage.open_local_path(answer_key_blob.storage_key) as ak_path:
                    parsed_ak = await deps.parser.parse(
                        ak_path,
                        answer_key_blob.mime_type,
                        document_id,
                        ParseOptions(
                            allow_vlm_fallback=allow_vlm,
                            max_vlm_pages=ctx.settings.max_vlm_pages_per_doc,
                            extract_images=False,
                            prefer_dense_tables=True,
                            usage_context=vision_ctx,
                        ),
                    )
                ak_text = "\n".join(page.markdown for page in parsed_ak.pages)
                answer_key = parse_answer_key_text(ak_text)
            elif answer_key_raw_text and answer_key_raw_text.strip():
                answer_key = parse_answer_key_text(answer_key_raw_text)
            else:
                answer_key = detect_trailing_answer_key(parsed.pages)

            segments = segment_past_exam_pages(parsed.pages)
            if not segments:
                segments = [
                    SegmentedQuestion(
                        question_number=None,
                        raw_text=page.markdown.strip(),
                        page_number=page.page_number,
                        derived_image_keys=list(page.extracted_image_keys),
                    )
                    for page in parsed.pages
                    if page.markdown.strip()
                ]
            if not segments:
                raise JobExecutionError(
                    "empty_document_text",
                    "No extractable questions were found in the past exam document.",
                    retryable=False,
                )

            await ctx.report_progress(
                current=3,
                total=5,
                stage_code="normalizing_questions",
                stage_message=f"Normalizando {len(segments)} questões em lotes estruturados.",
            )

            llm_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role=PAST_QUESTION_EXTRACTOR_ROLE,
                prompt_version=PAST_QUESTION_EXTRACTOR_PROMPT_VERSION,
            )

            trace_id = uuid4()
            question_rows: list[PastQuestion] = []
            segment_by_num = {
                seg.question_number: seg for seg in segments if seg.question_number is not None
            }

            for batch_idx, start in enumerate(
                range(0, len(segments), PAST_EXAM_EXTRACTOR_BATCH_SIZE)
            ):
                await ctx.check_cancelled()
                batch = segments[start : start + PAST_EXAM_EXTRACTOR_BATCH_SIZE]
                batch_keys = {
                    seg.question_number: answer_key[seg.question_number]
                    for seg in batch
                    if seg.question_number is not None and seg.question_number in answer_key
                }
                llm_response, raw_messages = await agent.extract_batch(
                    batch,
                    batch_keys,
                    context=llm_ctx,
                )

                async with ctx.session_factory() as session:
                    await deps.trace_repository.record_trace(
                        session,
                        record=AgentTraceRecord(
                            owner_id=ctx.job.owner_id,
                            exam_id=exam_id,
                            job_id=ctx.job.id,
                            trace_id=trace_id,
                            step_index=batch_idx,
                            agent_role=PAST_QUESTION_EXTRACTOR_ROLE,
                            prompt_version=PAST_QUESTION_EXTRACTOR_PROMPT_VERSION,
                            model=llm_response.model_used,
                            latency_ms=llm_response.latency_ms,
                            status=TraceStatus.SUCCESS,
                            structured_output_json=llm_response.data.model_dump(mode="json"),
                            raw_prompt_messages=raw_messages,
                        ),
                        store_full_prompts=ctx.settings.trace_store_full_prompts,
                    )
                    await session.commit()

                for item_idx, draft in enumerate(llm_response.data.questions):
                    matched_seg: SegmentedQuestion | None = None
                    if draft.question_number and draft.question_number in segment_by_num:
                        matched_seg = segment_by_num[draft.question_number]
                    elif item_idx < len(batch):
                        matched_seg = batch[item_idx]

                    q_num_clean = (
                        str(int(draft.question_number))
                        if draft.question_number and draft.question_number.isdigit()
                        else draft.question_number
                    )
                    # Official parsed answer key overrides LLM guess when available.
                    if q_num_clean is not None and q_num_clean in answer_key:
                        resolved_answer = answer_key[q_num_clean]
                    else:
                        resolved_answer = draft.correct_answer

                    derived_keys = (
                        list(matched_seg.derived_image_keys) if matched_seg is not None else []
                    )
                    has_visual = bool(draft.has_visual_dependency or derived_keys)
                    page_num = (
                        draft.page_number
                        if draft.page_number is not None
                        else (matched_seg.page_number if matched_seg is not None else None)
                    )

                    question_rows.append(
                        PastQuestion(
                            id=uuid4(),
                            exam_id=exam_id,
                            document_id=document_id,
                            question_number=q_num_clean,
                            question_type=draft.question_type,
                            stem=draft.stem.strip(),
                            options_json=[opt.model_dump() for opt in draft.options],
                            correct_answer=resolved_answer,
                            board=board,
                            exam_year=exam_year,
                            page_number=page_num,
                            has_visual_dependency=has_visual,
                            derived_image_keys=derived_keys,
                            is_active=True,
                        )
                    )

            await ctx.check_cancelled()
            await ctx.report_progress(
                current=4,
                total=5,
                stage_code="embedding_and_indexing",
                stage_message=f"Indexando {len(question_rows)} questões atômicas no Qdrant.",
            )

            embed_ctx = UsageContext(
                owner_id=ctx.job.owner_id,
                exam_id=exam_id,
                job_id=ctx.job.id,
                agent_role="embedding",
            )
            question_texts = [
                format_past_question_text(stem=q.stem, options_json=q.options_json)
                for q in question_rows
            ]
            dense_vectors = (
                await deps.embedding_service.embed_texts(question_texts, context=embed_ctx)
                if question_texts
                else []
            )
            sparse_vectors = encode_sparse_batch(question_texts, deps.sparse_encoder)

            async with ctx.session_factory() as session:
                await session.execute(
                    delete(PastQuestion).where(PastQuestion.document_id == document_id)
                )
                await session.flush()

                session.add_all(question_rows)
                await session.flush()

                resolved_links = await resolve_topic_links_for_items(
                    session=session,
                    owner_id=ctx.job.owner_id,
                    exam_id=exam_id,
                    default_topic_ids=default_topic_ids,
                    item_dense_vectors=dense_vectors,
                    item_sparse_vectors=sparse_vectors,
                    embedding_service=deps.embedding_service,
                    vector_store=deps.vector_store,
                    usage_context=embed_ctx,
                )

                topic_ids_per_question: list[list[UUID]] = []
                topic_links_created = 0
                for q_row, links in zip(question_rows, resolved_links, strict=True):
                    tids: list[UUID] = []
                    for topic_id, source, _sim in links:
                        session.add(
                            PastQuestionTopic(
                                past_question_id=q_row.id,
                                topic_id=topic_id,
                                source=source,
                            )
                        )
                        tids.append(topic_id)
                        topic_links_created += 1
                    topic_ids_per_question.append(tids)

                doc_row = await session.get(Document, document_id)
                if doc_row is not None:
                    doc_row.total_pages = parsed.total_pages
                    doc_row.vlm_pages_used = parsed.vlm_pages_used
                    doc_row.status = DocumentStatus.READY.value
                    doc_row.error_message = None
                await session.commit()

            await deps.vector_store.delete_by_document(ctx.job.owner_id, exam_id, document_id)
            if question_rows:
                points = [
                    build_past_question_vector_point(
                        owner_id=ctx.job.owner_id,
                        question=q_row,
                        topic_ids=topic_ids,
                        dense_vector=dense_vec,
                        sparse_encoder=deps.sparse_encoder,
                    )
                    for q_row, topic_ids, dense_vec in zip(
                        question_rows,
                        topic_ids_per_question,
                        dense_vectors,
                        strict=True,
                    )
                ]
                await deps.vector_store.upsert_points(points)

            await ctx.report_progress(
                current=5,
                total=5,
                stage_code="completed",
                stage_message=f"Prova antiga indexada com {len(question_rows)} questões.",
            )
            return {
                "document_id": str(document_id),
                "total_pages": parsed.total_pages,
                "vlm_pages_used": parsed.vlm_pages_used,
                "skipped_vlm_pages": parsed.skipped_vlm_pages,
                "questions_created": len(question_rows),
                "answer_key_entries": len(answer_key),
                "topic_links_created": topic_links_created,
            }
        except JobCancelledError:
            raise
        except Exception as exc:
            await mark_document_status(
                ctx.session_factory,
                document_id=document_id,
                status=DocumentStatus.FAILED,
                error_message=str(exc),
            )
            raise

    return handle_ingest_past_exam
