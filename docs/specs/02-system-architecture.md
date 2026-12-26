# 02 — Arquitetura do Sistema, Monorepo e Configuração

> **Status:** Aprovado para MVP | **Escopo:** Topologia Docker Compose, Orçamento de RAM, Estrutura do Monorepo, Arquitetura Interna (Backend e Frontend), Contratos de Fronteira (`Protocol`), Preparação Multiusuário e Catálogo Mestre de Variáveis de Ambiente.

---

## 1. Arquitetura Macro e Topologia de Contêineres

O **Scholia** é composto por duas microaplicações (**Backend** Python e **Frontend** React SPA) suportadas por um processo **Worker** assíncrono (compartilhando a mesma imagem Docker do Backend), **PostgreSQL 17** e **Qdrant**. Todos os serviços executam em uma rede Docker bridge privada (`scholia_net`), com portas publicadas no host estritamente em `127.0.0.1`.

```mermaid
flowchart TB
    User["Navegador Local (127.0.0.1)"]

    subgraph DockerHost["Docker Compose - rede scholia_net"]
        FE["frontend - Vite/Nginx (127.0.0.1:5173)"]
        BE["backend - FastAPI/Uvicorn (127.0.0.1:8000)"]
        WK["worker - Python SKIP LOCKED (sem porta exposta)"]
        PG[("postgres - PostgreSQL 17 Alpine (127.0.0.1:5432)")]
        QD[("qdrant - Qdrant Local (127.0.0.1:6333)")]
        VOL[("Volumes: pg_data, qdrant_data, storage_data")]
    end

    LLM["Provedores LLM, Embeddings e VLM (via litellm in-process)"]

    User -->|HTTP| FE
    User -->|REST e SSE| BE
    BE -->|SQLAlchemy async e LISTEN| PG
    BE -->|Leitura e upload CAS| VOL
    BE -->|Consulta vetorial e delete| QD
    WK -->|SKIP LOCKED e NOTIFY| PG
    WK -->|Parsing PDF e CAS| VOL
    WK -->|Upsert e busca híbrida RRF| QD
    WK -->|HTTPS Agno e litellm| LLM
    BE -.->|HTTPS health ou sync leve| LLM
```

### 1.1. Decisões Estruturais de Infraestrutura
- **Zero Redis / Zero Celery:** a fila de jobs usa `SELECT ... FOR UPDATE SKIP LOCKED` e notificações em tempo real usam `LISTEN/NOTIFY` nativos do PostgreSQL (detalhes em [03-data-storage-and-async.md](03-data-storage-and-async.md)).
- **`litellm` *in-process*:** a biblioteca Python `litellm` roda diretamente dentro do `LLMGateway` (sem container separado de *LiteLLM Proxy*), economizando ~200–350 MB de RAM e eliminando um salto de rede local.
- **Zero MinIO no MVP:** arquivos binários residem em volume Docker local (`storage_data`) atrás da interface `StorageService`, pronta para troca futura por S3/Cloudflare R2.
- **Execução de Migrations no Startup:** um serviço *one-shot* ou entrypoint idempotente do `backend` (`alembic upgrade head`) + validação da collection Qdrant e `system_embedding_config` garantem consistência antes de aceitar tráfego.

---

## 2. Orçamento de Memória RAM (Ambiente Local Sem GPU)

Para cumprir **RNF-01** (≤ 2,0 GB RAM em repouso / ≤ 3,5 GB RAM em pico), o `docker-compose.yml` aplica limites de memória (`mem_limit`) e tuning conservador em cada contêiner:

| Serviço | Imagem Base | Tuning / Restrição Chave | RAM Estimada (Idle) | RAM Estimada (Pico) | `mem_limit` Compose |
| :--- | :--- | :--- | :---: | :---: | :---: |
| `postgres` | `postgres:17-alpine` | `shared_buffers=128MB`, `work_mem=8MB`, `max_connections=40` | ~90 MB | ~250 MB | `512m` |
| `qdrant` | `qdrant/qdrant:latest` *(pinado por minor no Compose)* | `on_disk_payload: true`, collection única | ~120 MB | ~450 MB | `768m` |
| `backend` | `python:3.12-slim` (`uv`) | 1 worker Uvicorn local (`--workers 1`), sem PyTorch/ONNX | ~140 MB | ~300 MB | `512m` |
| `worker` | Mesma imagem do `backend` | `WORKER_MAX_CONCURRENT_INGESTION_JOBS=1` (parsing em streaming por página) | ~130 MB | ~650 MB | `1024m` |
| `frontend` | `node:22-alpine` (dev) / `nginx:alpine` (prod) | Vite SPA leve (sem SSR Next.js) | ~120 MB (dev) / ~20 MB (prod) | ~300 MB (dev) | `512m` |
| **Total Stack** | — | — | **~600 MB (dev)** | **~1,95 GB** | **3,3 GB teto somado** |

> **Margem de Segurança:** o teto somado (`3,3 GB`) permanece abaixo do RNF de `3,5 GB` em pico, enquanto o consumo típico em repouso (~600 MB) deixa ampla folga para o SO e IDE na máquina local.

---

## 3. Estrutura do Monorepo

```text
scholia/
├── AGENTS.md                           # Regras operacionais do projeto para IA
├── README.md                           # Visão geral e guia de setup rápido (PT-BR)
├── CHANGELOG.md                        # Gerenciado exclusivamente pelo release-please
├── Taskfile.yml                        # Automação padronizada de comandos (dev, check, test, openapi)
├── docker-compose.yml                  # Stack local completa (bind 127.0.0.1)
├── .env.example                        # Template canônico de variáveis de ambiente
├── .pre-commit-config.yaml             # Hooks leves (Ruff, Biome, Conventional Commits)
├── release-please-config.json          # Configuração de release unificada (ZeroVer pré-1.0)
├── .release-please-manifest.json       # Versão atual rastreada pelo release-please
├── .github/
│   ├── pull_request_template.md        # Template oficial validado pelo CI
│   └── workflows/
│       ├── ci.yml                      # PR checks (commits, PR template, lint/type, OpenAPI drift, tests)
│       └── release-please.yml          # Automação de Release PR, tag e GitHub Release
├── docs/
│   └── specs/
│       ├── 01-product-requirements.md
│       ├── 02-system-architecture.md
│       ├── 03-data-storage-and-async.md
│       ├── 04-api-and-frontend-contract.md
│       ├── 05-ingestion-and-rag.md
│       ├── 06-agentic-architecture-and-llm-ops.md
│       ├── 07-engineering-governance-and-testing.md
│       ├── 08-implementation-roadmap.md
│       └── changes/                    # Propostas incrementais pós-MVP (NNN-<slug>.md)
├── backend/
│   ├── Dockerfile                      # Multi-stage com uv (compartilhado por backend e worker)
│   ├── pyproject.toml                  # Dependências, Ruff (incl. D), mypy strict, Pytest, group eval
│   ├── uv.lock
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py
│   │   └── versions/
│   ├── scripts/
│   │   └── export_openapi.py           # Exporta openapi.json da app FastAPI sem subir servidor
│   ├── src/
│   │   └── scholia/
│   │       ├── __init__.py
│   │       ├── main.py                 # App factory FastAPI, lifespan, middleware, exception handlers
│   │       ├── worker.py               # Entrypoint do processo worker (SKIP LOCKED)
│   │       ├── core/                   # Infra transversal (config, db, logging, storage, errors, auth)
│   │       ├── db/
│   │       │   ├── base.py             # DeclarativeBase + mixins (UUID, timestamps, owner_id)
│   │       │   ├── session.py          # AsyncEngine / async_sessionmaker (psycopg v3)
│   │       │   └── models/             # Modelos SQLAlchemy centralizados (autogenerate limpo Alembic)
│   │       ├── modules/                # Monólito modular por domínio
│   │       │   ├── exams/              # router.py, schemas.py, service.py, repository.py
│   │       │   ├── syllabus/
│   │       │   ├── documents/
│   │       │   ├── ingestion/          # parsers/, chunkers/, pipelines/
│   │       │   ├── simulations/        # router.py, schemas.py, service.py, scoring.py, repository.py
│   │       │   ├── analytics/
│   │       │   └── jobs/               # router.py (REST+SSE), schemas.py, service.py, runner.py
│   │       └── ai/                     # Camada de IA desacoplada
│   │           ├── llm/                # protocol.py, litellm_gateway.py, cache.py, budget.py
│   │           ├── embeddings/         # protocol.py, litellm_embeddings.py, sparse_bm25.py
│   │           ├── retrieval/          # protocol.py, qdrant_store.py, retriever.py
│   │           ├── agents/             # syllabus_extractor.py, past_question_extractor.py, generator.py, critic.py
│   │           ├── workflows/          # simulation_generation.py (orquestração determinística + validação)
│   │           └── prompts/            # Templates versionados (v1/*.md ou *.py)
│   ├── tests/
│   │   ├── conftest.py                 # Fixtures compartilhadas, bloqueio de rede LLM
│   │   ├── fakes/                      # FakeLLMGateway, FakeEmbeddingService, InMemoryStorageService
│   │   ├── unit/
│   │   └── integration/
│   └── evals/                          # Isolado do CI (uv --group eval)
│       ├── datasets/                   # Golden Dataset versionado (mini-edital, bibliografia, provas)
│       └── test_rag_and_generation.py  # Suíte DeepEval sob demanda
└── frontend/
    ├── Dockerfile
    ├── package.json
    ├── pnpm-lock.yaml
    ├── tsconfig.json                   # strict: true
    ├── vite.config.ts
    ├── vitest.config.ts
    ├── biome.json
    ├── openapi-ts.config.ts            # Config @hey-api/openapi-ts (+ @tanstack/react-query)
    ├── index.html
    └── src/
        ├── main.tsx
        ├── app/                        # Router (React Router v7), QueryClientProvider, Layout shell
        ├── api/
        │   ├── client.ts               # Configuração baseURL/erros RFC 9457
        │   └── generated/              # Gerado exclusivamente por @hey-api/openapi-ts (read-only)
        ├── components/
        │   ├── ui/                     # Primitivos shadcn/ui
        │   └── shared/                 # MarkdownMathRenderer (KaTeX), JobProgressDrawer, ErrorBanner
        ├── features/
        │   ├── exams/
        │   ├── syllabus/
        │   ├── documents/
        │   ├── past-questions/
        │   ├── simulations/
        │   └── analytics/
        └── lib/                        # Formatadores, hooks SSE, utilitários puros
```

---

## 4. Arquitetura Interna das Microaplicações

### 4.1. Backend — Monólito Modular Pragmático
Cada módulo em `backend/src/scholia/modules/<domain>/` segue fluxo unidirecional estrito:

```text
Router (FastAPI HTTP/SSE + Pydantic I/O)
   └─► Service (regras de negócio, orquestração transacional, validação de invariantes)
         ├─► Repository (queries SQLAlchemy filtradas por owner_id)
         └─► Fronteiras via Protocol (StorageService, VectorStore, EmbeddingService, LLMGateway, DocumentParser)
```

**Regras de acoplamento entre módulos:**
- Routers **nunca** executam queries SQLAlchemy diretamente nem chamam SDKs externos.
- Serviços de um módulo podem invocar serviços de outro módulo (ex.: `simulations.service` chama `jobs.service` e `ai.workflows`), evitando ciclos de importação (dependência sempre em DAG).
- Modelos ORM ficam centralizados em `scholia/db/models/` para eliminar problemas de ordem de descoberta no `alembic revision --autogenerate` e relações circulares entre tabelas.
- **Injeção de Dependências:** centralizada em `scholia/core/dependencies.py` (FastAPI `Depends` na API e container explícito `WorkerDependencies` no processo `worker`), permitindo substituir facilmente qualquer adaptador real pelos fakes em `tests/fakes/`.

### 4.2. Frontend — Feature-Sliced SPA
- **Estado de Servidor:** 100% gerenciado por **TanStack Query** usando `queryOptions`/`mutationOptions` gerados por `@hey-api/openapi-ts` em `src/api/generated/`.
- **Progresso em Tempo Real:** hook customizado `useJobEvents(jobId)` em `src/lib/sse.ts` consome o endpoint SSE e invalida automaticamente as queries TanStack Query relacionadas (ex.: `documents`, `syllabus`, `simulations`) quando o job transita para `ready` ou `failed`.
- **Formulários:** **React Hook Form + Zod** para validação client-side alinhada aos limites do backend.
- **Renderização Acadêmica:** componente compartilhado `<MarkdownMathRenderer />` encapsulando `react-markdown`, `remark-gfm`, `remark-math` e `rehype-katex` com sanitização segura (sem HTML arbitrário não sanitizado).

---

## 5. Contratos de Fronteira (`typing.Protocol`)

Todas as integrações externas do Backend são definidas exclusivamente atrás destes 5 protocolos canônicos. As assinaturas abaixo servem como contrato de referência para `03`, `05`, `06` e `07`.

### 5.1. `StorageService` (`scholia/core/storage/protocol.py`)
```python
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class StoredBlob:
    """Metadata returned after storing a raw binary blob in content-addressed storage.

    Attributes:
        sha256 (str): Lowercase 64-character hexadecimal SHA-256 digest of the payload.
        storage_key (str): Backend-relative key locating the stored object.
        size_bytes (int): Exact byte length of the stored binary payload.
        already_existed (bool): Whether an identical blob was already present in storage.
    """

    sha256: str
    storage_key: str
    size_bytes: int
    already_existed: bool


class StorageService(Protocol):
    """Abstract binary object storage contract supporting local volumes and future S3/R2."""

    async def put_blob(self, data: bytes, content_type: str) -> StoredBlob:
        """Persist a raw file using content-addressed SHA-256 deduplication.

        Args:
            data (bytes): Raw binary file content to store.
            content_type (str): Validated MIME type of the uploaded file.

        Returns:
            StoredBlob: Storage key, SHA-256 hash, byte size, and deduplication flag.
        """
        ...

    async def put_derived(self, document_id: UUID, relative_path: str, data: bytes) -> str:
        """Persist a derived artifact (such as an extracted figure) scoped to a document.

        Args:
            document_id (UUID): Logical document identifier owning the derived artifact.
            relative_path (str): Safe relative file path under the document namespace.
            data (bytes): Raw binary payload of the derived artifact.

        Returns:
            str: Canonical storage key of the saved derived artifact.
        """
        ...

    async def get_bytes(self, storage_key: str) -> bytes:
        """Read the complete binary payload of a stored object.

        Args:
            storage_key (str): Canonical storage key previously returned by the service.

        Returns:
            bytes: Complete raw content of the object.

        Raises:
            FileNotFoundError: If ``storage_key`` does not exist in storage.
        """
        ...

    async def exists(self, storage_key: str) -> bool:
        """Check whether an object exists under the specified storage key.

        Args:
            storage_key (str): Canonical storage key to verify.

        Returns:
            bool: ``True`` if the object exists, ``False`` otherwise.
        """
        ...

    async def delete(self, storage_key: str) -> None:
        """Delete a stored object idempotently if it exists.

        Args:
            storage_key (str): Canonical storage key to remove.
        """
        ...

    def open_local_path(self, storage_key: str) -> AbstractAsyncContextManager[Path]:
        """Yield a readable local filesystem path for libraries requiring file paths.

        Args:
            storage_key (str): Canonical storage key of the target file.

        Returns:
            AbstractAsyncContextManager[Path]: Async context manager yielding a local ``Path``.
        """
        ...
```

### 5.2. `DocumentParser` (`scholia/modules/ingestion/parsers/protocol.py`)
```python
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ParseOptions:
    """Configuration options controlling hybrid PDF/text parsing behavior.

    Attributes:
        page_start (int | None): Optional 1-based inclusive start page filter.
        page_end (int | None): Optional 1-based inclusive end page filter.
        allow_vlm_fallback (bool): Whether failed triage pages may invoke the VLM fallback.
        max_vlm_pages (int): Maximum number of pages permitted for VLM fallback in this run.
        extract_images (bool): Whether embedded figures should be exported as derived assets.
    """

    page_start: int | None = None
    page_end: int | None = None
    allow_vlm_fallback: bool = True
    max_vlm_pages: int = 15
    extract_images: bool = True


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """Structured extraction result for a single document page.

    Attributes:
        page_number (int): 1-based page index in the original document.
        markdown (str): Extracted Markdown content (including tables and LaTeX when available).
        used_vlm (bool): Whether this page required multimodal VLM fallback.
        extracted_image_keys (list[str]): Storage keys of figures extracted from this page.
        warnings (list[str]): Non-fatal triage or extraction warnings for observability.
    """

    page_number: int
    markdown: str
    used_vlm: bool = False
    extracted_image_keys: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """Complete structured output emitted by a ``DocumentParser`` implementation.

    Attributes:
        total_pages (int): Total page count of the source document.
        toc (list[tuple[int, str, int]]): Table of contents entries as ``(level, title, page_number)``.
        pages (list[ParsedPage]): Ordered list of parsed pages within the requested range.
        vlm_pages_used (int): Count of pages processed via multimodal fallback.
        skipped_vlm_pages (list[int]): Pages flagged by triage that exceeded ``max_vlm_pages``.
    """

    total_pages: int
    toc: list[tuple[int, str, int]]
    pages: list[ParsedPage]
    vlm_pages_used: int = 0
    skipped_vlm_pages: list[int] = field(default_factory=list)


class DocumentParser(Protocol):
    """Abstract parser converting raw PDF, Markdown, or text files into structured pages."""

    async def parse(
        self,
        file_path: Path,
        mime_type: str,
        document_id: UUID,
        options: ParseOptions,
    ) -> ParsedDocument:
        """Extract structured text, TOC, tables, and optional figures from a source file.

        Args:
            file_path (Path): Local readable path to the source document.
            mime_type (str): Validated MIME type (e.g., ``application/pdf``, ``text/markdown``).
            document_id (UUID): Identifier used to namespace derived extracted figures.
            options (ParseOptions): Page range, triage, and VLM fallback limits.

        Returns:
            ParsedDocument: Structured pages, TOC metadata, and VLM fallback accounting.
        """
        ...
```

### 5.3. `EmbeddingService` (`scholia/ai/embeddings/protocol.py`)
```python
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class UsageContext:
    """Correlation metadata propagated to LLM and embedding calls for cost and trace accounting.

    Attributes:
        owner_id (UUID): Owner identifier used for daily budget enforcement and isolation.
        exam_id (UUID | None): Exam identifier associated with the operation, if applicable.
        job_id (UUID | None): Async job identifier enforcing per-job cost caps, if applicable.
        agent_role (str): Logical caller role (e.g., ``embedding``, ``question_generator``).
        prompt_version (str | None): Version tag of the prompt template, when applicable.
    """

    owner_id: UUID
    exam_id: UUID | None
    job_id: UUID | None
    agent_role: str
    prompt_version: str | None = None


class EmbeddingService(Protocol):
    """Abstract dense text embedding provider backed by LiteLLM APIs."""

    @property
    def model_name(self) -> str:
        """Return the configured canonical embedding model identifier."""
        ...

    @property
    def dimensions(self) -> int:
        """Return the fixed output vector dimensionality of the active embedding model."""
        ...

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        context: UsageContext,
    ) -> list[list[float]]:
        """Generate dense embedding vectors for a batch of document texts.

        Args:
            texts (Sequence[str]): Non-empty ordered texts to embed.
            context (UsageContext): Accounting and budget correlation metadata.

        Returns:
            list[list[float]]: Dense float vectors matching the order of ``texts``.
        """
        ...

    async def embed_query(self, text: str, *, context: UsageContext) -> list[float]:
        """Generate a dense embedding vector for a single retrieval query.

        Args:
            text (str): Query text to encode.
            context (UsageContext): Accounting and budget correlation metadata.

        Returns:
            list[float]: Dense vector with length equal to ``self.dimensions``.
        """
        ...
```

### 5.4. `VectorStore` (`scholia/ai/retrieval/protocol.py`)
```python
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID

DocType = Literal["syllabus", "bibliography", "past_exam"]


@dataclass(frozen=True, slots=True)
class SparseVectorData:
    """Sparse lexical vector representation used for deterministic BM25 hybrid retrieval.

    Attributes:
        indices (list[int]): Unique non-negative token bucket indices.
        values (list[float]): Term weights aligned positionally with ``indices``.
    """

    indices: list[int]
    values: list[float]


@dataclass(frozen=True, slots=True)
class VectorPoint:
    """Single point stored in the unified Qdrant collection.

    Attributes:
        point_id (UUID): Deterministic UUID matching the backing PostgreSQL entity ID.
        dense_vector (list[float]): Dense semantic embedding vector.
        sparse_vector (SparseVectorData): Sparse BM25 lexical vector.
        payload (dict[str, Any]): Filterable metadata containing ``owner_id``, ``exam_id``, and ``doc_type``.
    """

    point_id: UUID
    dense_vector: list[float]
    sparse_vector: SparseVectorData
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class HybridSearchQuery:
    """Tenant-isolated hybrid search specification combining dense and sparse vectors via RRF.

    Attributes:
        owner_id (UUID): Mandatory owner filter.
        exam_id (UUID): Mandatory exam tenant filter.
        doc_type (DocType): Target knowledge type to retrieve.
        dense_vector (list[float]): Query dense embedding vector.
        sparse_vector (SparseVectorData): Query sparse BM25 vector.
        topic_ids (list[UUID]): Optional syllabus topic filter (matches any if non-empty).
        limit (int): Maximum number of fused results to return.
        only_active (bool): Restrict retrieval to active points (``is_active = True``).
        exclude_point_ids (list[UUID]): Optional point IDs to exclude from results.
    """

    owner_id: UUID
    exam_id: UUID
    doc_type: DocType
    dense_vector: list[float]
    sparse_vector: SparseVectorData
    topic_ids: list[UUID] = field(default_factory=list)
    limit: int = 8
    only_active: bool = True
    exclude_point_ids: list[UUID] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RetrievedPoint:
    """Single ranked result returned by a hybrid search query.

    Attributes:
        point_id (UUID): Identifier of the matched entity (chunk, topic, or past question).
        score (float): RRF fusion relevance score.
        payload (dict[str, Any]): Stored metadata payload for citation and tracing.
    """

    point_id: UUID
    score: float
    payload: dict[str, Any]


class VectorStore(Protocol):
    """Abstract vector database contract backed by Qdrant (local container or ``:memory:``)."""

    async def ensure_collection(self, dimensions: int) -> None:
        """Create or verify the unified collection, named vectors, and payload indexes.

        Args:
            dimensions (int): Expected dense vector size matching ``EmbeddingService.dimensions``.
        """
        ...

    async def upsert_points(self, points: Sequence[VectorPoint]) -> None:
        """Insert or update vector points idempotently in batches.

        Args:
            points (Sequence[VectorPoint]): Points containing dense/sparse vectors and metadata.
        """
        ...

    async def delete_by_document(self, owner_id: UUID, exam_id: UUID, document_id: UUID) -> None:
        """Delete all points belonging to a specific document within an exam.

        Args:
            owner_id (UUID): Owner scope filter.
            exam_id (UUID): Exam scope filter.
            document_id (UUID): Source document identifier to purge.
        """
        ...

    async def delete_by_exam(self, owner_id: UUID, exam_id: UUID) -> None:
        """Delete all vector points belonging to an exam.

        Args:
            owner_id (UUID): Owner scope filter.
            exam_id (UUID): Exam identifier to purge completely.
        """
        ...

    async def update_payload(
        self,
        point_ids: Sequence[UUID],
        payload_patch: dict[str, Any],
    ) -> None:
        """Partially update payload fields (such as ``is_active`` or ``topic_ids``) for given points.

        Args:
            point_ids (Sequence[UUID]): Target point identifiers.
            payload_patch (dict[str, Any]): Key-value fields to merge into point payloads.
        """
        ...

    async def hybrid_search(self, query: HybridSearchQuery) -> list[RetrievedPoint]:
        """Execute dense + sparse RRF hybrid retrieval strictly scoped by owner and exam.

        Args:
            query (HybridSearchQuery): Vectors, tenant filters, and ranking limits.

        Returns:
            list[RetrievedPoint]: Ranked points ordered by descending fused score.
        """
        ...
```

### 5.5. `LLMGateway` (`scholia/ai/llm/protocol.py`)
```python
from dataclasses import dataclass
from decimal import Decimal
from typing import Generic, Literal, Protocol, TypeVar
from uuid import UUID

from pydantic import BaseModel

from scholia.ai.embeddings.protocol import UsageContext

ModelTier = Literal["fast", "strong", "critic", "vision"]
TModel = TypeVar("TModel", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class StructuredLLMRequest(Generic[TModel]):
    """Request payload for a structured LLM completion routed through LiteLLM.

    Attributes:
        tier (ModelTier): Logical model tier resolved via environment configuration.
        system_prompt (str): Versioned English system instructions.
        user_prompt (str): Rendered task input prompt.
        max_tokens (int): Hard output token limit for the call.
        temperature (float): Sampling temperature (low for extractors/critics).
        cache_key_seed (str | None): Deterministic seed enabling cache lookup for idempotent steps.
    """

    tier: ModelTier
    system_prompt: str
    user_prompt: str
    max_tokens: int
    temperature: float = 0.2
    cache_key_seed: str | None = None


@dataclass(frozen=True, slots=True)
class LLMResponse(Generic[TModel]):
    """Validated structured response and accounting metadata returned by ``LLMGateway``.

    Attributes:
        data (TModel): Parsed Pydantic model instance.
        model_used (str): Resolved provider/model identifier returned by LiteLLM.
        prompt_tokens (int): Input token count reported by the provider.
        completion_tokens (int): Output token count reported by the provider.
        estimated_cost_usd (Decimal): Estimated USD cost computed via ``litellm.completion_cost``.
        latency_ms (int): End-to-end call duration in milliseconds.
        cached (bool): Whether the result was served from ``llm_response_cache``.
    """

    data: TModel
    model_used: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Decimal
    latency_ms: int
    cached: bool = False


@dataclass(frozen=True, slots=True)
class LLMTextResponse:
    """Plain Markdown/text response returned by multimodal VLM page extraction.

    Attributes:
        text (str): Extracted Markdown and LaTeX representation of the rendered page.
        model_used (str): Resolved Vision model identifier.
        prompt_tokens (int): Input token count.
        completion_tokens (int): Output token count.
        estimated_cost_usd (Decimal): Estimated USD cost of the call.
        latency_ms (int): End-to-end call duration in milliseconds.
        cached (bool): Whether the result was served from ``llm_response_cache``.
    """

    text: str
    model_used: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Decimal
    latency_ms: int
    cached: bool = False


@dataclass(frozen=True, slots=True)
class BudgetStatus:
    """Current spend versus configured hard caps for an owner and optional job.

    Attributes:
        daily_spent_usd (Decimal): Cumulative UTC daily spend for the owner.
        daily_cap_usd (Decimal): Configured ``MAX_DAILY_COST_USD`` cap.
        job_spent_usd (Decimal): Cumulative spend for the current job (zero if no job).
        job_cap_usd (Decimal): Configured ``MAX_COST_USD_PER_JOB`` cap.
        allowed (bool): ``True`` when both daily and job spend remain below their caps.
    """

    daily_spent_usd: Decimal
    daily_cap_usd: Decimal
    job_spent_usd: Decimal
    job_cap_usd: Decimal
    allowed: bool


class LLMGateway(Protocol):
    """Abstract gateway encapsulating LiteLLM routing, caching, retries, and budget guards."""

    async def complete_structured(
        self,
        request: StructuredLLMRequest[TModel],
        response_model: type[TModel],
        *,
        context: UsageContext,
    ) -> LLMResponse[TModel]:
        """Execute a structured completion validated against ``response_model``.

        Args:
            request (StructuredLLMRequest[TModel]): Tier, prompts, limits, and optional cache seed.
            response_model (type[TModel]): Target Pydantic schema for structured output.
            context (UsageContext): Correlation context for ledger and budget checks.

        Returns:
            LLMResponse[TModel]: Validated schema instance and token/cost accounting.

        Raises:
            BudgetExceededError: If daily or per-job USD caps are reached prior to dispatch.
        """
        ...

    async def extract_from_image(
        self,
        image_bytes: bytes,
        prompt: str,
        *,
        cache_key_seed: str | None,
        context: UsageContext,
    ) -> LLMTextResponse:
        """Convert a rendered PDF page PNG into clean Markdown and LaTeX using the Vision tier.

        Args:
            image_bytes (bytes): PNG bytes of the rendered page.
            prompt (str): Extraction instructions specifying Markdown/LaTeX formatting.
            cache_key_seed (str | None): Deterministic hash enabling page-level response caching.
            context (UsageContext): Correlation context for ledger and budget checks.

        Returns:
            LLMTextResponse: Extracted Markdown/LaTeX content and accounting metadata.

        Raises:
            BudgetExceededError: If daily or per-job USD caps are reached prior to dispatch.
        """
        ...

    async def check_budget(self, owner_id: UUID, job_id: UUID | None = None) -> BudgetStatus:
        """Evaluate current daily and job spend against configured hard caps.

        Args:
            owner_id (UUID): Owner whose daily spend ledger is checked.
            job_id (UUID | None, optional): Active job identifier. Defaults to ``None``.

        Returns:
            BudgetStatus: Current spend totals, caps, and authorization flag.
        """
        ...
```

---

## 6. Preparação Mínima para Evolução Multiusuário

1. **Identidade Desacoplada (`owner_id`):** todas as rotas protegíveis injetam `owner_id: UUID = Depends(get_current_user_id)`. No MVP, `get_current_user_id()` retorna `settings.default_local_user_id`. Todas as queries SQL e filtros do Qdrant exigem `owner_id` como parâmetro obrigatório. Para habilitar autenticação online no futuro, basta substituir a implementação de `get_current_user_id()` por validação JWT/OIDC.
2. **CORS Estrito:** `CORSMiddleware` lê `CORS_ORIGINS` (lista explícita, nunca `*` combinado com `allow_credentials=True`).
3. **Configuração Fail-Fast:** `scholia/core/config.py` usa `pydantic-settings` (`BaseSettings`) validando tipos, faixas numéricas e presença de credenciais correspondentes aos provedores configurados nos modelos ativos no startup da API e do Worker.

---

## 7. Catálogo Mestre de Variáveis de Ambiente (`.env.example` SSOT)

Todas as especificações subsequentes (`03` a `07`) devem referenciar exclusivamente os nomes exatos definidos nesta tabela.

| Variável | Tipo | Obrigatória | Default Local | Descrição |
| :--- | :--- | :---: | :--- | :--- |
| `APP_ENV` | `development \| production \| test` | Não | `development` | Perfil de execução da aplicação. |
| `APP_HOST` | `str` | Não | `0.0.0.0` | Interface de escuta dentro do container (bind no host sempre `127.0.0.1` via Compose). |
| `APP_PORT` | `int` | Não | `8000` | Porta HTTP da API FastAPI. |
| `API_V1_PREFIX` | `str` | Não | `/api/v1` | Prefixo versionado das rotas REST/SSE. |
| `CORS_ORIGINS` | `list[str]` (JSON) | Não | `["http://localhost:5173"]` | Origens permitidas no CORS. |
| `DEFAULT_LOCAL_USER_ID` | `UUID` | Não | `00000000-0000-4000-8000-000000000001` | Identificador `owner_id` fixo no modo local single-user. |
| `UPLOAD_MAX_FILE_SIZE_MB` | `int` | Não | `100` | Tamanho máximo aceito por arquivo enviado via upload multipart (MB). |
| `POSTGRES_DB` | `str` | Sim | `scholia` | Nome do banco PostgreSQL no Compose. |
| `POSTGRES_USER` | `str` | Sim | `scholia` | Usuário PostgreSQL no Compose. |
| `POSTGRES_PASSWORD` | `SecretStr` | Sim | *(definir no `.env`)* | Senha do PostgreSQL (sem default em produção). |
| `DATABASE_URL` | `PostgresDsn` | Sim | `postgresql+psycopg://scholia:<pwd>@postgres:5432/scholia` | URL assíncrona SQLAlchemy 2.0 + `psycopg` v3. |
| `DB_POOL_SIZE` | `int` | Não | `10` | Tamanho base do pool de conexões SQLAlchemy. |
| `DB_MAX_OVERFLOW` | `int` | Não | `10` | Conexões extras permitidas sob pico. |
| `QDRANT_URL` | `HttpUrl` | Sim | `http://qdrant:6333` | URL HTTP do serviço Qdrant. |
| `QDRANT_API_KEY` | `SecretStr \| None` | Não | `""` | Chave opcional do Qdrant (vazia no uso local). |
| `QDRANT_COLLECTION_NAME` | `str` | Não | `scholia_knowledge` | Nome da collection única do Qdrant. |
| `STORAGE_BACKEND` | `local` | Não | `local` | Implementação ativa de `StorageService` (`s3` reservado pós-MVP). |
| `STORAGE_LOCAL_ROOT` | `Path` | Não | `/data/storage` | Diretório raiz montado no volume Docker `storage_data`. |
| `WORKER_POLL_INTERVAL_SECONDS` | `float` | Não | `2.0` | Intervalo de fallback polling do worker quando ocioso. |
| `WORKER_MAX_CONCURRENT_JOBS` | `int` | Não | `2` | Limite total de jobs simultâneos no worker. |
| `WORKER_MAX_CONCURRENT_INGESTION_JOBS` | `int` | Não | `1` | Semáforo dedicado para jobs de ingestão PDF (protege teto de 3,5 GB RAM). |
| `WORKER_LOCK_TIMEOUT_SECONDS` | `int` | Não | `600` | Tempo sem heartbeat após o qual um job preso é elegível para recuperação. |
| `WORKER_HEARTBEAT_INTERVAL_SECONDS` | `int` | Não | `30` | Frequência de renovação do heartbeat do job em execução. |
| `JOB_DEFAULT_MAX_ATTEMPTS` | `int` | Não | `3` | Número máximo de tentativas automáticas para falhas transitórias. |
| `SSE_KEEPALIVE_SECONDS` | `int` | Não | `15` | Intervalo de envio de comentário keep-alive nas conexões SSE. |
| `MAX_VLM_PAGES_PER_DOC` | `int` | Não | `15` | Limite máximo de páginas elegíveis ao fallback multimodal VLM por documento. |
| `VLM_RENDER_DPI` | `int` | Não | `150` | Resolução DPI de renderização PNG para páginas enviadas ao VLM (`150`–`200`). |
| `PDF_MIN_CHARS_PER_PAGE` | `int` | Não | `80` | Limiar mínimo de caracteres úteis na triagem de páginas possivelmente escaneadas. |
| `PDF_MAX_CORRUPTED_CHAR_RATIO` | `float` | Não | `0.05` | Razão máxima tolerada de glifos corrompidos/CID antes de acionar triagem VLM. |
| `EMBEDDING_MODEL` | `str` | Sim | `openai/text-embedding-3-small` | Modelo de embeddings via LiteLLM (ex. alt.: `gemini/gemini-embedding-001`). |
| `EMBEDDING_DIMENSIONS` | `int` | Sim | `1536` | Dimensionalidade fixa esperada (`768` se usar `gemini-embedding-001` via MRL). |
| `EMBEDDING_BATCH_SIZE` | `int` | Não | `64` | Quantidade de textos por chamada em lote à API de embeddings. |
| `OPENAI_API_KEY` | `SecretStr \| None` | Condicional | `""` | Chave OpenAI (obrigatória se algum modelo configurado usar prefixo `openai/`). |
| `GEMINI_API_KEY` | `SecretStr \| None` | Condicional | `""` | Chave Google Gemini (obrigatória se algum modelo usar prefixo `gemini/`). |
| `ANTHROPIC_API_KEY` | `SecretStr \| None` | Condicional | `""` | Chave Anthropic (obrigatória se algum modelo usar prefixo `anthropic/`). |
| `LLM_MODEL_FAST` | `str` | Sim | `gemini/gemini-2.5-flash` | Tier econômico (extração de ementa, provas antigas e mapeamento de tópicos). |
| `LLM_MODEL_STRONG` | `str` | Sim | `gemini/gemini-2.5-pro` | Tier forte (geração de questões e escólios fundamentados). |
| `LLM_MODEL_CRITIC` | `str \| None` | Não | `""` | Tier do agente Crítico (quando vazio, herda `LLM_MODEL_STRONG`). |
| `LLM_MODEL_VISION` | `str \| None` | Não | `""` | Tier Vision para fallback VLM de páginas (quando vazio, herda `LLM_MODEL_FAST`). |
| `LLM_REQUEST_TIMEOUT_SECONDS` | `int` | Não | `90` | Timeout individual por chamada ao provedor via LiteLLM. |
| `LLM_MAX_RETRIES` | `int` | Não | `3` | Retentativas com backoff exponencial em erros transitórios (429/5xx). |
| `LLM_CACHE_ENABLED` | `bool` | Não | `true` | Habilita cache determinístico em PostgreSQL para etapas de extração/VLM. |
| `MAX_COST_USD_PER_JOB` | `Decimal` | Não | `1.00` | Teto rígido de gasto estimado (USD) por job individual. |
| `MAX_DAILY_COST_USD` | `Decimal` | Não | `5.00` | Teto rígido diário UTC de gasto estimado (USD) por `owner_id`. |
| `MAX_REFINEMENT_ROUNDS` | `int` | Não | `2` | Número máximo de rodadas de refinamento Gerador ↔ Crítico por questão. |
| `LOG_LEVEL` | `DEBUG \| INFO \| WARNING \| ERROR` | Não | `INFO` | Nível mínimo de log do Loguru. |
| `LOG_FORMAT` | `pretty \| json` | Não | `pretty` | Formato de saída do Loguru (`json` recomendado para coleta/diagnóstico). |
| `TRACE_STORE_FULL_PROMPTS` | `bool` | Não | `true` | Persiste mensagens completas de prompt em `agent_execution_traces`. |
| `TRACE_RETENTION_DAYS` | `int` | Não | `30` | Dias de retenção dos prompts completos antes de expurgo/limpeza programada. |
| `VITE_API_BASE_URL` | `HttpUrl` | Sim (FE) | `http://localhost:8000` | URL base da API FastAPI consumida pelo Frontend SPA. |
