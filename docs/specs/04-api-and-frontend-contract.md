# 04 — Contrato da API (REST/SSE), OpenAPI-TS e Especificação do Frontend

> **Status:** Aprovado para MVP | **Escopo:** Convenções HTTP/RFC 9457, Catálogo Completo de Endpoints REST e SSE, Schemas Pydantic Canônicos, Pipeline de Geração `@hey-api/openapi-ts` e Arquitetura Funcional de Telas e Estado React.
> **Referências:** Requisitos em [01-product-requirements.md](01-product-requirements.md); tabelas e protocolo SSE em [03-data-storage-and-async.md](03-data-storage-and-async.md).

---

## 1. Convenções REST, Paginação e Erros (RFC 9457)

- **Prefixo Versionado:** todas as rotas de aplicação residem sob `/api/v1` (`API_V1_PREFIX`).
- **Serialização JSON:** `snake_case` em payloads JSON de API (gerado automaticamente por Pydantic v2 e tipado fielmente em TypeScript pelo `@hey-api/openapi-ts`). Datas em ISO 8601 UTC (`Z`); decimais monetários/notas como string ou número conforme schema explícito (`Decimal` serializado com precisão fixa para evitar artefatos de ponto flutuante em UI de custos).
- **Paginação Padrão (`PaginatedResponse[T]`):**
  - Query params: `page: int = 1` (`>= 1`), `page_size: int = 20` (`1..100`).
  - Envelope: `{ "items": [...], "total": 124, "page": 1, "page_size": 20, "total_pages": 7 }`.
- **Upload Multipart:** limitado a `UPLOAD_MAX_FILE_SIZE_MB` (padrão `100 MB`). MIME types permitidos no MVP: `application/pdf`, `text/markdown`, `text/plain` (e `text/csv` apenas para arquivo anexo `answer_key_file`).
- **Envelope de Erros — RFC 9457 (`application/problem+json`):**
  ```json
  {
    "type": "https://scholia.local/errors/insufficient-bibliography",
    "title": "Insufficient Bibliography Coverage",
    "status": 422,
    "detail": "One or more selected syllabus topics have no active indexed bibliography chunks.",
    "error_code": "insufficient_bibliography",
    "instance": "/api/v1/exams/3fa85f64-5717-4562-b3fc-2c963f66afa6/simulations",
    "request_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
    "meta": {
      "uncovered_topic_ids": ["11111111-1111-4111-8111-111111111111"]
    }
  }
  ```

### 1.1. Códigos de Erro de Domínio Canônicos

| HTTP | `error_code` | Quando Ocorre |
| :---: | :--- | :--- |
| `400` | `invalid_state_transition` | Tentativa de responder simulado já `completed`, iniciar simulado em `generating` ou mover tópico para dentro de seu próprio descendente. |
| `400` | `invalid_page_range` | `page_range_start > page_range_end` ou fora do intervalo de páginas do PDF. |
| `404` | `resource_not_found` | Recurso inexistente ou pertencente a outro `owner_id`. |
| `409` | `duplicate_document_in_exam` | Upload de arquivo cujo `sha256` já existe no mesmo `exam_id` (`meta.existing_document_id`). |
| `413` | `file_too_large` | Arquivo excede `UPLOAD_MAX_FILE_SIZE_MB`. |
| `415` | `unsupported_media_type` | MIME type ou assinatura mágica do arquivo fora da lista permitida. |
| `422` | `validation_error` | Falha de validação Pydantic nos dados de entrada (`meta.errors`). |
| `422` | `insufficient_bibliography` | Pré-validação de `RF-09` reprovada: tópicos selecionados sem chunks ativos (`meta.uncovered_topic_ids`). |
| `429` | `budget_exceeded` | Gasto diário UTC do usuário já atingiu `MAX_DAILY_COST_USD` antes de enfileirar operação de IA. |
| `503` | `embedding_config_mismatch` | Divergência detectada entre `.env` e `system_embedding_config` exigindo reindexação. |

---

## 2. Catálogo Completo de Endpoints (REST + SSE)

### 2.1. Sistema e Saúde
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/health` | `200` | Verifica PostgreSQL, Qdrant, estado de `system_embedding_config` e versão da aplicação. |
| `POST` | `/api/v1/system/reindex-embeddings` | `202` | Enfileira job `reindex_embeddings` para re-vetorizar `document_chunks`, `syllabus_topics` e `past_questions` após troca de `EMBEDDING_MODEL`. |

### 2.2. Exames (`RF-01`)
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/exams` | `200` | Lista paginada de exames do proprietário com contadores resumidos (tópicos, documentos, simulados concluídos, taxa média de acerto). |
| `POST` | `/api/v1/exams` | `201` | Cria novo exame. |
| `GET` | `/api/v1/exams/{exam_id}` | `200` | Detalhes completos do exame e resumo de cobertura bibliográfica. |
| `PATCH` | `/api/v1/exams/{exam_id}` | `200` | Atualização parcial de metadados e regras padrão de pontuação. |
| `DELETE` | `/api/v1/exams/{exam_id}` | `204` | Remove exame, dependentes relacionais, pontos no Qdrant e executa GC de blobs órfãos. |

### 2.3. Ementa / Edital (`RF-02`, `RF-03`)
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/exams/{exam_id}/syllabus` | `200` | Retorna árvore hierárquica aninhada de tópicos com `active_chunk_count` (direto e agregado) e `past_question_count` por nó. |
| `POST` | `/api/v1/exams/{exam_id}/syllabus/topics` | `201` | Cria nó manual na árvore da ementa e indexa no Qdrant. |
| `PATCH` | `/api/v1/exams/{exam_id}/syllabus/topics/{topic_id}` | `200` | Edita `code`, `title`, `description`, `parent_id` ou `order_index` (valida ausência de ciclo e atualiza Qdrant). |
| `POST` | `/api/v1/exams/{exam_id}/syllabus/reorder` | `200` | Reordena em lote pares `(topic_id, parent_id, order_index)` em uma única transação. |
| `DELETE` | `/api/v1/exams/{exam_id}/syllabus/topics/{topic_id}` | `204` | Remove nó e sua subárvore no PostgreSQL e no Qdrant. |

### 2.4. Documentos e Ingestão (`RF-02`, `RF-04`, `RF-05`, `RF-06`)
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/exams/{exam_id}/documents` | `200` | Lista paginada filtrável por `doc_type` e `status`. |
| `POST` | `/api/v1/exams/{exam_id}/documents` | `202` | Upload `multipart/form-data` (`file`, `doc_type`, `work_title`, `author`, `board`, `exam_year`, `page_range_start`, `page_range_end`, `topic_ids`, `answer_key_file`, `answer_key_text`, `allow_vlm_fallback`). Persiste blob/documento e enfileira job correspondente (`ingest_*`), retornando `{document, job}`. |
| `GET` | `/api/v1/exams/{exam_id}/documents/{document_id}` | `200` | Detalhes do documento, métricas de extração (`total_pages`, `vlm_pages_used`, contagem de chunks/questões). |
| `GET` | `/api/v1/exams/{exam_id}/documents/{document_id}/chunks` | `200` | Lista paginada dos chunks bibliográficos persistidos (com metadados de escólio e `topic_ids`). |
| `PATCH` | `/api/v1/exams/{exam_id}/documents/{document_id}` | `200` | Atualiza `work_title`, `author`, `board`, `exam_year` ou `default_topic_ids` (propaga atualização de payload no Qdrant). |
| `POST` | `/api/v1/exams/{exam_id}/documents/{document_id}/reprocess` | `202` | Re-enfileira a ingestão do documento (limpando chunks/questões antigos antes de regravar). |
| `DELETE` | `/api/v1/exams/{exam_id}/documents/{document_id}` | `204` | Remove documento, chunks/questões associadas, vetores no Qdrant e executa GC de blobs. |

### 2.5. Curadoria de Questões de Provas Antigas (`RF-07`)
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/exams/{exam_id}/past-questions` | `200` | Lista paginada filtrável por `document_id`, `topic_id`, `board`, `exam_year`, `is_active`, `has_visual_dependency` e busca textual `q`. |
| `GET` | `/api/v1/exams/{exam_id}/past-questions/{question_id}` | `200` | Detalhe completo da questão extraída e chaves de figuras derivadas. |
| `PATCH` | `/api/v1/exams/{exam_id}/past-questions/{question_id}` | `200` | Edita enunciado, alternativas, `correct_answer`, `topic_ids`, `has_visual_dependency` ou `is_active` (sincroniza Qdrant imediatamente). |
| `DELETE` | `/api/v1/exams/{exam_id}/past-questions/{question_id}` | `204` | Remove questão do PostgreSQL e do Qdrant. |

### 2.6. Simulados, Player e Correção com Escólios (`RF-09` a `RF-12`)
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/exams/{exam_id}/simulations` | `200` | Histórico paginado de simulados do exame com status, data e pontuação. |
| `POST` | `/api/v1/exams/{exam_id}/simulations` | `202` | Pré-valida cobertura bibliográfica dos `topic_ids` selecionados (`422 insufficient_bibliography` se houver lacuna) e teto diário (`429 budget_exceeded`). Cria `simulations(status='generating')` + job `generate_simulation` e retorna `{simulation, job}`. |
| `GET` | `/api/v1/simulations/{simulation_id}` | `200` | **Projeção sensível ao estado:** enquanto `status in ('ready', 'in_progress')`, retorna questões **sem** `correct_answer`, `explanation` e `citations` (evitando vazamento de gabarito no player); quando `status == 'completed'`, retorna gabarito completo, pontuação e escólios com citações verificáveis. |
| `POST` | `/api/v1/simulations/{simulation_id}/start` | `200` | Transiciona `ready -> in_progress` e registra `started_at`. |
| `PUT` | `/api/v1/simulations/{simulation_id}/answers/{question_id}` | `200` | Salva/atualiza resposta (`selected_answer`, `flagged_for_review`) de forma idempotente enquanto `in_progress`. |
| `POST` | `/api/v1/simulations/{simulation_id}/submit` | `200` | Finaliza simulado (`in_progress -> completed`), calcula nota (Regras 3.2 de `01`), trava respostas imutáveis e retorna payload completo de correção + escólios. |
| `DELETE` | `/api/v1/simulations/{simulation_id}` | `204` | Exclui simulado e suas questões/citações/respostas. |

### 2.7. Analytics e Consumo LLM (`RF-13`, `RF-14`)
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/exams/{exam_id}/analytics/topics` | `200` | Retorna árvore da ementa enriquecida com estatísticas de desempenho (respondidas, acertos, erros, brancos, acurácia direta e rollup hierárquico). |
| `GET` | `/api/v1/analytics/llm-usage` | `200` | Filtros `exam_id` e `days` (padrão `30`): retorna gasto diário UTC atual vs. `MAX_DAILY_COST_USD`, totais de tokens, taxa de cache e agrupamentos por exame, `agent_role` e `model`. |

### 2.8. Jobs Assíncronos, SSE e Traces (`RF-08`, `RF-15`)
| Método | Rota | Status | Descrição |
| :--- | :--- | :---: | :--- |
| `GET` | `/api/v1/jobs` | `200` | Lista paginada de jobs filtrável por `exam_id`, `status` e `job_type`. |
| `GET` | `/api/v1/jobs/{job_id}` | `200` | Estado completo do job (usado para hidratação inicial e fallback REST). |
| `POST` | `/api/v1/jobs/{job_id}/cancel` | `202` | Solicita cancelamento cooperativo (`cancel_requested = true`, ou cancela imediatamente se `pending`). |
| `GET` | `/api/v1/jobs/{job_id}/events` | `200` (`text/event-stream`) | Stream SSE alimentado por `LISTEN/NOTIFY` com evento inicial `snapshot` e atualizações incrementais `progress`, `ready`, `failed`, `cancelled`. |
| `GET` | `/api/v1/jobs/{job_id}/traces` | `200` | Lista ordenada de `agent_execution_traces` do job (chunks recuperados com scores, veredictos do Crítico, latências e `prompt_version`). |

---

## 3. Schemas Pydantic Canônicos (Contratos Chave)

Abaixo estão os contratos de referência que orientam a geração do `openapi.json`. Todos usam Pydantic v2 com `model_config = ConfigDict(from_attributes=True)`.

```python
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

QuestionFormat = Literal["multiple_choice", "true_false"]
DifficultyLevel = Literal["easy", "medium", "hard", "mixed"]
DocType = Literal["syllabus", "bibliography", "past_exam"]
JobStatus = Literal["pending", "processing", "ready", "failed", "cancelled"]
SimulationStatus = Literal["generating", "ready", "in_progress", "completed", "failed"]


class ExamCreate(BaseModel):
    """Payload to create a new study exam configuration."""

    name: str = Field(min_length=2, max_length=200)
    description: str | None = None
    institution: str | None = Field(default=None, max_length=150)
    board: str | None = Field(default=None, max_length=150)
    target_year: int | None = Field(default=None, ge=1990, le=2100)
    language: str = Field(default="pt-BR", min_length=2, max_length=16)
    default_question_format: QuestionFormat = "multiple_choice"
    options_count: Literal[4, 5] = 5
    wrong_answer_penalty: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"), le=Decimal("2.00"))
    allow_blank: bool = True


class SyllabusTopicNode(BaseModel):
    """Recursive syllabus tree node enriched with coverage metrics."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_id: UUID | None
    code: str | None
    title: str
    description: str | None
    order_index: int
    depth: int
    direct_chunk_count: int
    total_chunk_count: int
    past_question_count: int
    children: list["SyllabusTopicNode"] = Field(default_factory=list)


class SimulationCreate(BaseModel):
    """Configuration payload to enqueue an asynchronous simulation generation job."""

    title: str = Field(min_length=2, max_length=250)
    topic_ids: list[UUID] = Field(min_length=1)
    question_count: int = Field(ge=1, le=50)
    question_format: QuestionFormat | None = None
    difficulty: DifficultyLevel = "mixed"
    use_past_exam_style: bool = True
    time_limit_minutes: int | None = Field(default=None, ge=1, le=600)


class QuestionCitationRead(BaseModel):
    """Verifiable bibliographic scholium citation attached to a completed simulation question."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    chunk_id: UUID | None
    source_available: bool
    option_label: str | None
    quoted_excerpt: str
    work_title: str
    author: str | None
    chapter: str | None
    section: str | None
    page_start: int | None
    page_end: int | None


class SimulationOptionPlayer(BaseModel):
    """Sanitized option payload exposed during active simulation execution (no answers/explanations)."""

    label: str
    text: str


class SimulationOptionReview(SimulationOptionPlayer):
    """Full option payload exposed exclusively after simulation submission."""

    explanation: str


class JobRead(BaseModel):
    """Canonical representation of an asynchronous processing job."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    exam_id: UUID | None
    job_type: str
    status: JobStatus
    progress_current: int
    progress_total: int
    stage_code: str | None
    stage_message: str | None
    result_json: dict[str, object] | None
    error_code: str | None
    error_message: str | None
    attempts: int
    max_attempts: int
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
```

---

## 4. Contrato Único OpenAPI → TypeScript (`@hey-api/openapi-ts`)

### 4.1. Fluxo de Geração e Verificação de Drift
1. **`backend/scripts/export_openapi.py`:** importa a factory `create_app()` do FastAPI (sem abrir conexão de banco nem subir Uvicorn), chama `app.openapi()` e grava `backend/openapi.json` (determinístico, chaves ordenadas).
2. **`frontend/openapi-ts.config.ts`:** lê `../backend/openapi.json` e gera em `frontend/src/api/generated/`:
   - `types.gen.ts` (tipos TypeScript estritos, compatíveis com OpenAPI 3.1 + Pydantic v2);
   - `sdk.gen.ts` (client `fetch` tipado);
   - `@tanstack/react-query.gen.ts` (`queryOptions` e `mutationOptions` prontos para TanStack Query v5).
3. **Automação (`Taskfile.yml`):**
   - `task openapi:sync` → executa `export_openapi.py` + `pnpm --dir frontend openapi:generate` + `biome format --write src/api/generated`.
   - `task openapi:check` (obrigatório no CI) → executa `task openapi:sync` e falha com código ≠ 0 se `git status --porcelain backend/openapi.json frontend/src/api/generated` não estiver vazio.
4. **Contrato Tipado de Eventos SSE:** como OpenAPI 3.1 não gera hooks `EventSource`, o arquivo manual `frontend/src/lib/sse.ts` define a interface `JobSseEvent` espelhando exatamente o payload `pg_notify` de [03-data-storage-and-async.md](03-data-storage-and-async.md#53-notificações-em-tempo-real-listennotify--sse).

### 4.2. Sincronização SSE ↔ TanStack Query

```mermaid
flowchart LR
    UI["Acao do Usuario (Upload ou Gerar Simulado)"] --> MUT["TanStack Mutation (POST 202)"]
    MUT --> DRAWER["JobProgressDrawer abre com job_id"]
    DRAWER --> GET["GET /api/v1/jobs/id (hidratacao inicial)"]
    DRAWER --> SSE["EventSource GET /api/v1/jobs/id/events"]
    SSE -->|progress| CACHE["Atualiza estado local da barra de progresso"]
    SSE -->|ready| INV["queryClient.invalidateQueries por job_type"]
    SSE -->|failed ou cancelled| ERR["Exibe alerta RFC 9457 ou error_message"]
    INV --> REFRESH["UI recarrega ementa, documentos ou simulado"]
```

**Tabela de Invalidação Automática de Queries ao concluir um Job (`status === 'ready'`):**
- `ingest_syllabus` → invalida `syllabus`, `documents`, `exams`.
- `ingest_bibliography` → invalida `documents`, `syllabus` (atualiza `total_chunk_count`), `analytics`.
- `ingest_past_exam` → invalida `documents`, `past-questions`, `syllabus`.
- `generate_simulation` → invalida `simulations`, `analytics/llm-usage` e oferece CTA direto *"Iniciar Simulado"*.
- `reindex_embeddings` → invalida `health`, `documents`.

---

## 5. Especificação do Frontend (Rotas, Telas e Fluxos Críticos)

### 5.1. Mapa de Rotas (React Router v7 SPA)

| Rota | Feature / Tela | Requisitos Atendidos |
| :--- | :--- | :--- |
| `/` | Dashboard de Exames (cards de exames, botão criar exame, acesso rápido a custos e jobs ativos) | `RF-01`, `RF-08` |
| `/exams/:examId` | Visão Geral do Exame (resumo dos 4 pilares: cobertura da ementa, documentos prontos, último simulado, atalhos) | `RF-01`, `RF-13` |
| `/exams/:examId/syllabus` | Editor de Árvore da Ementa (importação de edital com `page_range` + CRUD hierárquico + badge de cobertura bibliográfica por nó) | `RF-02`, `RF-03` |
| `/exams/:examId/documents` | Acervo de Bibliografia e Provas Antigas (upload multipart com deduplicação, gabarito separado para provas, tabela de status, inspeção de chunks) | `RF-04`, `RF-05`, `RF-06`, `RF-08` |
| `/exams/:examId/past-questions` | Curadoria Leve de Provas Antigas (filtros por banca/ano/tópico/dependência visual, edição rápida de enunciado/alternativas/gabarito e toggle `is_active`) | `RF-07` |
| `/exams/:examId/simulations/new` | Configurador de Simulado (seletor em árvore de tópicos mostrando quais possuem chunks ativos, quantidade `1..50`, dificuldade, *few-shot*, tempo limite) | `RF-09`, `RF-10` |
| `/simulations/:simulationId/take` | Player de Simulado (enunciado e alternativas com `<MarkdownMathRenderer />`, painel lateral de navegação, bandeira de revisão, cronômetro opcional, autosave, modal de confirmação de envio) | `RF-11` |
| `/simulations/:simulationId/review` | Revisão e Correção com Escólios (placar detalhado, filtro todas/erradas/marcadas, explicação alternativa por alternativa e `<ScholiaCitationCard />` expansível com obra, capítulo, página e trecho literal) | `RF-12` |
| `/exams/:examId/analytics` | Histórico de Simulados e Matriz de Desempenho por Tópico (árvore com barras de acurácia, rollup nos nós pai, destaque para tópicos `< 60%` e CTA *"Gerar simulado focado nas lacunas"*) | `RF-13` |
| `/costs` | Painel de Consumo LLM e Jobs (barra de consumo diário UTC frente a `MAX_DAILY_COST_USD`, quebra por exame/agente/modelo, taxa de cache e histórico de jobs com visualização de traces `RF-15`) | `RF-08`, `RF-14`, `RF-15` |

### 5.2. Componentes Compartilhados Críticos e Regras de UX
1. **`<MarkdownMathRenderer content={string} />`:**
   - Pipeline: `react-markdown` + `remark-gfm` (tabelas, listas, código) + `remark-math` + `rehype-katex` (`katex/dist/katex.min.css`).
   - **Segurança:** HTML bruto desabilitado por padrão (não usar `rehype-raw`), prevenindo XSS em textos extraídos de PDFs externos.
2. **`<JobProgressDrawer />`:**
   - Componente global persistente no layout shell exibindo jobs ativos em segundo plano com barra de progresso (`progress_current / progress_total`), mensagem de etapa em PT-BR e botão de cancelamento cooperativo.
   - Se a conexão SSE cair momentaneamente, exibe indicador discreto de reconexão e faz fallback temporário via `GET /api/v1/jobs/{id}` até o `EventSource` restabelecer.
3. **Estados de Bloqueio e Erro Acionáveis:**
   - **Tópicos sem bibliografia (`RF-09`):** no seletor de tópicos do configurador de simulado, nós com `total_chunk_count === 0` exibem badge *"Sem bibliografia"* e ficam desabilitados por padrão (além da proteção equivalente no backend retornando `422 insufficient_bibliography`), com link direto para `/exams/:examId/documents`.
   - **Orçamento atingido (`429 budget_exceeded`):** banner claro informando o teto `MAX_DAILY_COST_USD` ou `MAX_COST_USD_PER_JOB` atingido e link para `/costs`.
   - **Upload duplicado (`409 duplicate_document_in_exam`):** toast/alerta apontando para o documento já existente no exame.
   - **Mismatch de Embeddings (`503 embedding_config_mismatch`):** banner no topo da aplicação informando o modelo antigo vs. atual no `.env` e botão para disparar `POST /api/v1/system/reindex-embeddings`.
