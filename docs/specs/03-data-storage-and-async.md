# 03 — Modelo de Dados Relacional, Storage de Arquivos e Assincronismo

> **Status:** Aprovado para MVP | **Escopo:** Schema PostgreSQL 17 (SQLAlchemy 2.0 async + Alembic), `LocalFilesystemStorage` (CAS + deduplicação em 2 níveis), Engine de Jobs (`SKIP LOCKED`), Política de Retentativas/Cancelamento e Protocolo `LISTEN/NOTIFY` → SSE.
> **Referências:** Variáveis de ambiente em [02-system-architecture.md](02-system-architecture.md#7-catálogo-mestre-de-variáveis-de-ambiente-envexample-ssot); contratos `StorageService` em [02-system-architecture.md](02-system-architecture.md#51-storageservice-scholiacorestorageprotocolpy).

---

## 1. Convenções de Modelagem PostgreSQL e Alembic

- **Engine e Driver:** PostgreSQL 17 Alpine com SQLAlchemy 2.0 assíncrono (`psycopg` v3 async) e migrações gerenciadas exclusivamente pelo **Alembic** (`backend/alembic/versions/`).
- **Chaves Primárias:** `UUID` (`uuid4` gerado na aplicação com fallback `gen_random_uuid()` no banco).
- **Datas e Horários:** sempre `TIMESTAMPTZ` em UTC (`created_at`, `updated_at` padronizados via `TimestampMixin`).
- **Enums Evolutivos:** persistidos como `VARCHAR(n)` com `CHECK (...)` explícito (mapeados a `StrEnum` em Python) em vez de `CREATE TYPE ... AS ENUM`, evitando bloqueios transacionais do `ALTER TYPE` em futuras evoluções pós-MVP.
- **Isolamento de Proprietário (`owner_id`):** todas as entidades raiz e tabelas de auditoria carregam `owner_id UUID NOT NULL` indexado, preenchido no MVP com `DEFAULT_LOCAL_USER_ID` (sem FK para tabela `users` no MVP, preparando migração não destrutiva futura).
- **Convenção de Nomes Alembic (`MetaData.naming_convention`):**
  - `pk`: `pk_%(table_name)s`
  - `fk`: `fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s`
  - `uq`: `uq_%(table_name)s_%(column_0_name)s`
  - `ix`: `ix_%(table_name)s_%(column_0_name)s`
  - `ck`: `ck_%(table_name)s_%(constraint_name)s`

---

## 2. Diagrama Entidade-Relacionamento (ER)

```mermaid
erDiagram
    exams ||--o{ syllabus_topics : "possui arvore"
    syllabus_topics ||--o{ syllabus_topics : "pai de"
    exams ||--o{ documents : "possui acervo"
    stored_files ||--o{ documents : "blob principal"
    stored_files ||--o{ documents : "blob gabarito"
    documents ||--o{ document_chunks : "gera chunks"
    document_chunks ||--o{ chunk_topics : "vincula"
    syllabus_topics ||--o{ chunk_topics : "classifica"
    documents ||--o{ past_questions : "extrai questoes"
    past_questions ||--o{ past_question_topics : "vincula"
    syllabus_topics ||--o{ past_question_topics : "classifica"
    exams ||--o{ simulations : "possui simulados"
    jobs ||--o| simulations : "produz"
    simulations ||--o{ simulation_questions : "contem"
    syllabus_topics ||--o{ simulation_questions : "referencia"
    simulation_questions ||--o{ question_citations : "fundamenta"
    document_chunks ||--o{ question_citations : "lastreia"
    simulations ||--o{ simulation_answers : "registra"
    simulation_questions ||--o| simulation_answers : "respondida por"
    exams ||--o{ jobs : "enfileira"
    jobs ||--o{ agent_execution_traces : "emite traces"
    jobs ||--o{ llm_usage_logs : "registra custo"
```

---

## 3. Especificação das Tabelas Relacionais

### 3.1. `exams`
Entidade raiz de um concurso, vestibular ou certificação.

| Coluna | Tipo SQL | Restrições | Descrição |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Identificador do exame. |
| `owner_id` | `UUID` | `NOT NULL`, `INDEX` | Proprietário do exame (`DEFAULT_LOCAL_USER_ID` no MVP). |
| `name` | `VARCHAR(200)` | `NOT NULL` | Nome do exame (ex.: *"Auditoria Fiscal — SEFAZ"*). |
| `description` | `TEXT` | `NULL` | Descrição livre opcional. |
| `institution` | `VARCHAR(150)` | `NULL` | Órgão, universidade ou certificadora. |
| `board` | `VARCHAR(150)` | `NULL` | Banca organizadora (ex.: Cebraspe, FGV, AWS). |
| `target_year` | `SMALLINT` | `NULL`, `CHECK (1990..2100)` | Ano alvo da avaliação. |
| `language` | `VARCHAR(16)` | `NOT NULL`, `DEFAULT 'pt-BR'` | Código BCP 47 que controla o idioma do conteúdo gerado pela IA. |
| `default_question_format` | `VARCHAR(32)` | `NOT NULL`, `DEFAULT 'multiple_choice'`, `CHECK IN ('multiple_choice', 'true_false')` | Formato padrão de questões do exame. |
| `options_count` | `SMALLINT` | `NOT NULL`, `DEFAULT 5`, `CHECK IN (4, 5)` | Número de alternativas em `multiple_choice`. |
| `wrong_answer_penalty` | `NUMERIC(4,2)` | `NOT NULL`, `DEFAULT 0.00`, `CHECK (0.00..2.00)` | Penalidade aplicada em erros de `true_false`. |
| `allow_blank` | `BOOLEAN` | `NOT NULL`, `DEFAULT true` | Permite deixar questão sem resposta sem penalidade. |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamps UTC. |

### 3.2. `syllabus_topics`
Árvore hierárquica da ementa (Disciplina → Tópico → Subtópico).

| Coluna | Tipo SQL | Restrições | Descrição |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Identificador do tópico (igual ao `point_id` no Qdrant). |
| `exam_id` | `UUID` | `NOT NULL`, `FK -> exams.id ON DELETE CASCADE` | Exame ao qual pertence. |
| `parent_id` | `UUID` | `NULL`, `FK -> syllabus_topics.id ON DELETE CASCADE` | Nó pai (`NULL` para raízes/disciplinas). |
| `code` | `VARCHAR(40)` | `NULL` | Código do edital (ex.: `"2.1.3"`). |
| `title` | `VARCHAR(300)` | `NOT NULL` | Título do tópico. |
| `description` | `TEXT` | `NULL` | Detalhamento ou subitens descritivos. |
| `order_index` | `INTEGER` | `NOT NULL`, `DEFAULT 0` | Posição de ordenação entre irmãos. |
| `depth` | `SMALLINT` | `NOT NULL`, `DEFAULT 0`, `CHECK (0..6)` | Profundidade na árvore (protege contra ciclos/recursão infinita). |
| `source_document_id` | `UUID` | `NULL`, `FK -> documents.id ON DELETE SET NULL` | Edital que originou o nó (quando extraído via IA). |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamps UTC. |

- **Índices:** `ix_syllabus_topics_tree (exam_id, parent_id, order_index)`.
- **Invariante de serviço:** proibido mover um nó para debaixo de si mesmo ou de um de seus descendentes (verificação de ciclo antes de `UPDATE`).

### 3.3. `stored_files` (Deduplicação Física — Nível 1)
Registro global de blobs binários imutáveis no armazenamento *content-addressed*.

| Coluna | Tipo SQL | Restrições | Descrição |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Identificador interno do blob. |
| `sha256` | `CHAR(64)` | `NOT NULL`, `UNIQUE` | Hash SHA-256 hexadecimal minúsculo do conteúdo bruto. |
| `storage_key` | `VARCHAR(512)` | `NOT NULL`, `UNIQUE` | Caminho relativo canônico (`blobs/<2-hex>/<sha256>`). |
| `mime_type` | `VARCHAR(120)` | `NOT NULL` | MIME validado no upload. |
| `size_bytes` | `BIGINT` | `NOT NULL`, `CHECK (> 0)` | Tamanho exato em bytes. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamp UTC de criação. |

### 3.4. `documents` (Deduplicação Lógica por Exame — Nível 2)
Registro lógico de cada edital, obra bibliográfica ou caderno de prova antiga associado a um exame.

| Coluna | Tipo SQL | Restrições | Descrição |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | Identificador lógico do documento. |
| `owner_id` | `UUID` | `NOT NULL`, `INDEX` | Proprietário do registro. |
| `exam_id` | `UUID` | `NOT NULL`, `FK -> exams.id ON DELETE CASCADE` | Exame proprietário. |
| `stored_file_id` | `UUID` | `NOT NULL`, `FK -> stored_files.id ON DELETE RESTRICT` | Blob principal (PDF/MD/TXT). |
| `answer_key_file_id` | `UUID` | `NULL`, `FK -> stored_files.id ON DELETE RESTRICT` | Blob opcional de gabarito separado (`past_exam`). |
| `answer_key_raw_text` | `TEXT` | `NULL` | Gabarito opcional colado como texto (`past_exam`). |
| `doc_type` | `VARCHAR(32)` | `NOT NULL`, `CHECK IN ('syllabus', 'bibliography', 'past_exam')` | Tipo do documento (define pipeline de ingestão). |
| `sha256` | `CHAR(64)` | `NOT NULL` | Hash do blob principal para unicidade por exame. |
| `original_filename` | `VARCHAR(255)` | `NOT NULL` | Nome original do arquivo enviado. |
| `work_title` | `VARCHAR(300)` | `NULL` | Título da obra/edital/prova (usado nas citações de escólio). |
| `author` | `VARCHAR(200)` | `NULL` | Autor ou organizador (para bibliografia). |
| `board` | `VARCHAR(150)` | `NULL` | Banca (para `past_exam`). |
| `exam_year` | `SMALLINT` | `NULL` | Ano de aplicação (para `past_exam`). |
| `page_range_start` | `INTEGER` | `NULL`, `CHECK (>= 1)` | Página inicial opcional (1-based) para filtro de extração. |
| `page_range_end` | `INTEGER` | `NULL`, `CHECK (>= page_range_start)` | Página final opcional (1-based). |
| `default_topic_ids` | `JSONB` | `NOT NULL`, `DEFAULT '[]'` | Lista de UUIDs de tópicos pré-selecionados pelo usuário no upload. |
| `status` | `VARCHAR(24)` | `NOT NULL`, `DEFAULT 'pending'`, `CHECK IN ('pending', 'processing', 'ready', 'failed')` | Estado consolidado de ingestão. |
| `total_pages` | `INTEGER` | `NULL` | Total de páginas detectadas no documento. |
| `vlm_pages_used` | `INTEGER` | `NOT NULL`, `DEFAULT 0` | Quantidade de páginas processadas por fallback multimodal VLM. |
| `error_message` | `TEXT` | `NULL` | Mensagem resumida da última falha de ingestão. |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamps UTC. |

- **Constraints e Índices:** `UNIQUE (exam_id, sha256)` (`uq_documents_exam_sha256`), `ix_documents_exam_type (owner_id, exam_id, doc_type)`.

### 3.5. `document_chunks` e `chunk_topics` (Dual Storage para Escólios)
Persiste o texto e os metadados bibliográficos de cada chunk vetorizado no Qdrant, permitindo validação programática de escólios por FK e reindexação sem re-parsear PDFs.

| Tabela / Coluna | Tipo SQL | Restrições | Descrição |
| :--- | :--- | :--- | :--- |
| **`document_chunks.id`** | `UUID` | `PK` | **Idêntico ao `point_id` no Qdrant.** |
| `exam_id` | `UUID` | `NOT NULL`, `FK -> exams.id ON DELETE CASCADE`, `INDEX` | Escopo do exame. |
| `document_id` | `UUID` | `NOT NULL`, `FK -> documents.id ON DELETE CASCADE`, `INDEX` | Obra bibliográfica de origem. |
| `chunk_index` | `INTEGER` | `NOT NULL` | Ordem sequencial do chunk no documento. |
| `content` | `TEXT` | `NOT NULL` | Texto limpo em Markdown/LaTeX do trecho. |
| `content_hash` | `CHAR(64)` | `NOT NULL` | SHA-256 do texto normalizado (útil para deduplicação/cache). |
| `token_count` | `INTEGER` | `NOT NULL`, `CHECK (> 0)` | Contagem estimada de tokens do chunk. |
| `work_title` | `VARCHAR(300)` | `NOT NULL` | Título da obra para exibição no escólio. |
| `author` | `VARCHAR(200)` | `NULL` | Autor da obra. |
| `chapter` | `VARCHAR(300)` | `NULL` | Capítulo extraído via TOC/heading. |
| `section` | `VARCHAR(300)` | `NULL` | Seção ou subtítulo imediato. |
| `page_start` / `page_end` | `INTEGER` | `NULL` | Intervalo de páginas (1-based) coberto pelo chunk. |
| `is_active` | `BOOLEAN` | `NOT NULL`, `DEFAULT true` | Permite desativar chunks sem perder integridade histórica. |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamp UTC. |
| **`chunk_topics.chunk_id`** | `UUID` | `PK`, `FK -> document_chunks.id ON DELETE CASCADE` | Chunk vinculado. |
| **`chunk_topics.topic_id`** | `UUID` | `PK`, `FK -> syllabus_topics.id ON DELETE CASCADE`, `INDEX` | Tópico da ementa vinculado. |
| `chunk_topics.source` | `VARCHAR(16)` | `NOT NULL`, `CHECK IN ('manual', 'auto')` | Origem do vínculo (manual no upload/edição ou auto-mapeamento vetorial). |
| `chunk_topics.similarity_score` | `REAL` | `NULL` | Score de similaridade quando `source = 'auto'`. |

- **Constraints e Índices:** `UNIQUE (document_id, chunk_index)` em `document_chunks`; `ix_document_chunks_exam_active (exam_id, is_active)`; `ix_chunk_topics_topic_id (topic_id)` (torna instantânea a checagem de cobertura bibliográfica de `RF-09`).

### 3.6. `past_questions` e `past_question_topics`
Armazena cada questão completa extraída de provas antigas (1 linha = 1 ponto vetorial no Qdrant).

| Coluna (`past_questions`) | Tipo SQL | Restrições | Descrição |
| :--- | :--- | :--- | :--- |
| `id` | `UUID` | `PK` | **Idêntico ao `point_id` no Qdrant.** |
| `exam_id` | `UUID` | `NOT NULL`, `FK -> exams.id ON DELETE CASCADE`, `INDEX` | Escopo do exame. |
| `document_id` | `UUID` | `NOT NULL`, `FK -> documents.id ON DELETE CASCADE`, `INDEX` | Caderno de prova de origem. |
| `question_number` | `VARCHAR(32)` | `NULL` | Numeração original na prova (ex.: `"14"`). |
| `question_type` | `VARCHAR(32)` | `NOT NULL`, `CHECK IN ('multiple_choice', 'true_false')` | Formato identificado. |
| `stem` | `TEXT` | `NOT NULL` | Enunciado completo em Markdown/LaTeX. |
| `options_json` | `JSONB` | `NOT NULL`, `DEFAULT '[]'` | Lista ordenada `[{"label": "A", "text": "..."}]` (vazia em `true_false`). |
| `correct_answer` | `VARCHAR(16)` | `NULL` | Gabarito oficial (`"A"`–`"E"`, `"TRUE"`, `"FALSE"` ou `NULL` se anulada/pendente). |
| `board` | `VARCHAR(150)` | `NULL` | Banca organizadora. |
| `exam_year` | `SMALLINT` | `NULL` | Ano da prova. |
| `page_number` | `INTEGER` | `NULL` | Página inicial da questão no PDF. |
| `has_visual_dependency` | `BOOLEAN` | `NOT NULL`, `DEFAULT false` | Indica se a questão referencia figura, gráfico ou imagem. |
| `derived_image_keys` | `JSONB` | `NOT NULL`, `DEFAULT '[]'` | Chaves de imagens derivadas extraídas da página (read-only). |
| `is_active` | `BOOLEAN` | `NOT NULL`, `DEFAULT true` | Controle de curadoria (`RF-07`): apenas `true` entra em *few-shot*. |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | `NOT NULL` | Timestamps UTC. |

- **Tabela associativa `past_question_topics`:** `(past_question_id UUID PK FK CASCADE, topic_id UUID PK FK CASCADE, source VARCHAR(16) CHECK IN ('manual', 'auto'))`.

### 3.7. `simulations`, `simulation_questions`, `question_citations` e `simulation_answers`

| Tabela | Colunas Principais e Restrições | Regras e Invariantes |
| :--- | :--- | :--- |
| **`simulations`** | `id` (PK), `owner_id` (UUID NOT NULL, idx), `exam_id` (FK `exams` CASCADE, idx), `job_id` (UUID NULL FK `jobs` SET NULL), `title` (VARCHAR 250 NOT NULL), `status` (`'generating' \| 'ready' \| 'in_progress' \| 'completed' \| 'failed'`), `question_format`, `options_count`, `wrong_answer_penalty`, `allow_blank`, `requested_question_count` (SMALLINT `1..50`), `difficulty` (`'easy' \| 'medium' \| 'hard' \| 'mixed'`), `use_past_exam_style` (BOOL), `selected_topic_ids` (JSONB NOT NULL), `time_limit_minutes` (INT NULL), `started_at`, `submitted_at`, `elapsed_seconds`, `correct_count`, `wrong_count`, `blank_count`, `raw_score` (NUMERIC 6,2), `net_score` (NUMERIC 6,2), `percentage` (NUMERIC 5,2), `created_at`, `updated_at`. | Snapshot completo das regras de pontuação do exame no momento da criação, garantindo que edições futuras no exame não alterem notas históricas. |
| **`simulation_questions`** | `id` (PK), `simulation_id` (FK `simulations` CASCADE), `topic_id` (UUID NULL FK `syllabus_topics` SET NULL, idx), `topic_title_snapshot` (VARCHAR 300 NOT NULL), `order_index` (SMALLINT NOT NULL), `question_type` (`'multiple_choice' \| 'true_false'`), `difficulty` (`'easy' \| 'medium' \| 'hard'`), `stem` (TEXT NOT NULL), `options_json` (JSONB NOT NULL — `[{"label": "A", "text": "...", "explanation": "..."}]`), `correct_answer` (VARCHAR 16 NOT NULL), `general_scholium` (TEXT NOT NULL), `refinement_rounds` (SMALLINT NOT NULL DEFAULT 0), `created_at`. | `UNIQUE (simulation_id, order_index)`. Mantém `topic_title_snapshot` para preservar histórico caso o tópico da ementa seja renomeado/excluído. |
| **`question_citations`** | `id` (PK), `simulation_question_id` (FK `simulation_questions` CASCADE, idx), `chunk_id` (UUID NULL FK `document_chunks.id` ON DELETE SET NULL, idx), `option_label` (VARCHAR 16 NULL — `"A"`..`"E"`, `"TRUE"`, `"FALSE"`, `"GENERAL"`), `quoted_excerpt` (TEXT NOT NULL), `work_title_snapshot` (VARCHAR 300 NOT NULL), `author_snapshot` (VARCHAR 200 NULL), `chapter_snapshot` (VARCHAR 300 NULL), `section_snapshot` (VARCHAR 300 NULL), `page_start_snapshot` (INT NULL), `page_end_snapshot` (INT NULL), `created_at`. | **Invariante RNF-02:** na criação (`INSERT`), um trigger PostgreSQL `BEFORE INSERT` valida `NEW.chunk_id IS NOT NULL` e que `document_chunks.exam_id = simulations.exam_id`. O `ON DELETE SET NULL` + colunas `*_snapshot` permitem que o usuário exclua um livro antigo no futuro sem quebrar escólios de simulados já realizados. |
| **`simulation_answers`** | `id` (PK), `simulation_id` (FK `simulations` CASCADE), `simulation_question_id` (FK `simulation_questions` CASCADE), `selected_answer` (VARCHAR 16 NULL), `flagged_for_review` (BOOL NOT NULL DEFAULT false), `is_correct` (BOOL NULL), `score_delta` (NUMERIC 5,2 NULL), `answered_at` (TIMESTAMPTZ NOT NULL). | `UNIQUE (simulation_id, simulation_question_id)`. Imutável após `simulations.status = 'completed'`. |

### 3.8. `jobs`, `llm_usage_logs`, `llm_response_cache`, `agent_execution_traces` e `system_embedding_config`

| Tabela | Colunas Principais | Índices / Restrições Críticas |
| :--- | :--- | :--- |
| **`jobs`** | `id` (PK), `owner_id` (UUID NOT NULL), `exam_id` (UUID NULL FK `exams` CASCADE), `job_type` (`'ingest_syllabus' \| 'ingest_bibliography' \| 'ingest_past_exam' \| 'generate_simulation' \| 'reindex_embeddings'`), `status` (`'pending' \| 'processing' \| 'ready' \| 'failed' \| 'cancelled'`), `priority` (SMALLINT DEFAULT 0), `progress_current` (INT DEFAULT 0), `progress_total` (INT DEFAULT 0), `stage_code` (VARCHAR 64 NULL), `stage_message` (VARCHAR 300 NULL), `payload_json` (JSONB), `result_json` (JSONB NULL), `error_code` (VARCHAR 64 NULL), `error_message` (TEXT NULL), `attempts` (SMALLINT DEFAULT 0), `max_attempts` (SMALLINT DEFAULT 3), `next_run_at` (TIMESTAMPTZ DEFAULT now()), `locked_by` (VARCHAR 120 NULL), `locked_at` (TIMESTAMPTZ NULL), `heartbeat_at` (TIMESTAMPTZ NULL), `cancel_requested` (BOOL DEFAULT false), `created_at`, `updated_at`, `completed_at`. | Índice parcial de fila: `ix_jobs_claimable (priority DESC, next_run_at ASC, created_at ASC) WHERE status = 'pending'`; índice `ix_jobs_owner_exam (owner_id, exam_id, created_at DESC)`. |
| **`llm_usage_logs`** | `id` (PK), `owner_id` (UUID NOT NULL), `exam_id` (UUID NULL FK `exams` SET NULL), `job_id` (UUID NULL FK `jobs` SET NULL), `agent_role` (VARCHAR 64 NOT NULL), `model` (VARCHAR 120 NOT NULL), `tier` (VARCHAR 24 NOT NULL), `prompt_tokens` (INT NOT NULL), `completion_tokens` (INT NOT NULL), `estimated_cost_usd` (NUMERIC 10,6 NOT NULL), `latency_ms` (INT NOT NULL), `cached` (BOOL NOT NULL DEFAULT false), `created_at` (TIMESTAMPTZ NOT NULL). | `ix_llm_usage_owner_day (owner_id, created_at DESC)` para verificação de `MAX_DAILY_COST_USD`; `ix_llm_usage_job (job_id)` para `MAX_COST_USD_PER_JOB`. |
| **`llm_response_cache`** | `cache_key` (CHAR 64 PK — SHA-256 de `model + prompt_version + input_hash`), `model` (VARCHAR 120 NOT NULL), `prompt_version` (VARCHAR 32 NOT NULL), `response_json` (JSONB NOT NULL), `created_at`, `last_accessed_at`. | Usado para etapas determinísticas (extração de ementa, provas antigas e páginas VLM) de forma que retries não paguem duas vezes. |
| **`agent_execution_traces`** | `id` (PK), `owner_id` (UUID NOT NULL), `exam_id` (UUID NULL FK `exams` CASCADE), `job_id` (UUID NOT NULL FK `jobs` CASCADE), `trace_id` (UUID NOT NULL), `step_index` (INT NOT NULL), `agent_role` (VARCHAR 64 NOT NULL), `prompt_version` (VARCHAR 32 NOT NULL), `model` (VARCHAR 120 NOT NULL), `retrieved_chunks_json` (JSONB NOT NULL), `few_shot_question_ids` (JSONB NOT NULL), `tool_calls_json` (JSONB NOT NULL), `raw_prompt_messages` (JSONB NULL), `structured_output_json` (JSONB NULL), `critic_verdict_json` (JSONB NULL), `latency_ms` (INT NOT NULL), `status` (`'success' \| 'rejected' \| 'error'`), `error_message` (TEXT NULL), `created_at`. | `ix_traces_job_step (job_id, step_index ASC)`; `ix_traces_created_at (created_at)` para rotina de limpeza de `raw_prompt_messages` após `TRACE_RETENTION_DAYS`. |
| **`system_embedding_config`** | `id` (SMALLINT PK CHECK `id = 1`), `embedding_model` (VARCHAR 120 NOT NULL), `embedding_dimensions` (INT NOT NULL), `qdrant_collection_name` (VARCHAR 120 NOT NULL), `updated_at` (TIMESTAMPTZ NOT NULL). | Singleton guard de **RNF-08**: gravado no primeiro boot; mismatch subsequente com `.env` interrompe startup até confirmação de reindexação. |

---

## 4. Storage de Arquivos (`LocalFilesystemStorage`) e Ciclo de Vida de Blobs

### 4.1. Layout Content-Addressed (CAS) no Volume Docker
Montado em `STORAGE_LOCAL_ROOT` (padrão `/data/storage`):

```text
/data/storage/
├── tmp/                                   # Arquivos temporários antes de rename atômico
├── blobs/
│   └── <sha256[0:2]>/
│       └── <sha256>                       # Arquivo bruto imutável (deduplicação global)
└── derived/
    └── <document_id>/
        └── page_<num>_img_<idx>.png       # Figuras extraídas de provas/bibliografia
```

### 4.2. Invariantes de Escrita, Leitura e Deleção Segura (GC)
1. **Escrita Atômica:** `put_blob` calcula SHA-256 em streaming, verifica se `blobs/<prefix>/<sha256>` já existe; caso contrário, grava em `tmp/<uuid>.part` e executa `os.replace()` atômico para o destino final (evitando blobs corrompidos em queda de energia/OOM).
2. **Proteção contra Path Traversal:** `put_derived` valida que `relative_path` não contém `..`, barra inicial ou symlinks escapando de `derived/<document_id>/`.
3. **Deduplicação em 2 Níveis no Upload:**
   - Calcula `sha256` → busca `(exam_id, sha256)` em `documents`. Se já existir no mesmo exame, aborta com `409 Conflict` (`duplicate_document_in_exam`).
   - Chama `put_blob` → faz `INSERT INTO stored_files ... ON CONFLICT (sha256) DO NOTHING` e seleciona `stored_files.id`.
   - Cria o registro em `documents` apontando para `stored_file_id`.
4. **Exclusão Segura (Documento ou Exame):**
   - Exclui os pontos correspondentes no Qdrant (`VectorStore.delete_by_document` ou `delete_by_exam`).
   - Remove as linhas no PostgreSQL (em transação); para cada `stored_file_id` afetado, adquire `SELECT id, storage_key FROM stored_files WHERE id = :id FOR UPDATE` e verifica se não restam referências em `documents.stored_file_id` nem `documents.answer_key_file_id`.
   - Se órfão, deleta a linha de `stored_files` na transação e, após o `COMMIT`, chama `StorageService.delete(storage_key)` e remove o diretório `derived/<document_id>/`.

---

## 5. Engine de Jobs Assíncronos (`SKIP LOCKED`) e Protocolo SSE

### 5.1. Máquina de Estados de `jobs`

```mermaid
stateDiagram-v2
    [*] --> pending : Enfileirado via API (202)
    pending --> processing : Worker claim (SKIP LOCKED)
    pending --> cancelled : Cancelado antes do inicio
    processing --> ready : Concluido com sucesso
    processing --> pending : Falha transitoria e attempts menor que max_attempts
    processing --> failed : Erro fatal, budget_exceeded ou max_attempts atingido
    processing --> cancelled : cancel_requested checado entre etapas
    ready --> [*]
    failed --> [*]
    cancelled --> [*]
```

### 5.2. Algoritmo do Worker (`scholia/worker.py`)
1. **Semáforos de Proteção de Memória:**
   - Semáforo global `WORKER_MAX_CONCURRENT_JOBS` (padrão `2`).
   - Semáforo específico de ingestão `WORKER_MAX_CONCURRENT_INGESTION_JOBS` (padrão `1`) adquirido antes de reivindicar jobs com `job_type LIKE 'ingest_%'`, protegendo o teto de **3,5 GB de RAM** de **RNF-01**.
2. **Query Atômica de Claim (`SKIP LOCKED`):**
   ```sql
   UPDATE jobs
   SET status = 'processing',
       locked_by = :worker_id,
       locked_at = now(),
       heartbeat_at = now(),
       attempts = attempts + 1,
       updated_at = now()
   WHERE id = (
       SELECT id
       FROM jobs
       WHERE status = 'pending'
         AND next_run_at <= now()
         AND (:allow_ingestion OR job_type NOT LIKE 'ingest_%')
       ORDER BY priority DESC, next_run_at ASC, created_at ASC
       FOR UPDATE SKIP LOCKED
       LIMIT 1
   )
   RETURNING *;
   ```
3. **Heartbeat e Recuperação de Jobs Órfãos:**
   - Enquanto um job executa, uma coroutine paralela atualiza `heartbeat_at = now()` a cada `WORKER_HEARTBEAT_INTERVAL_SECONDS` (padrão `30s`).
   - Um varredor periódico no worker verifica registros em `status = 'processing'` com `heartbeat_at < now() - interval 'WORKER_LOCK_TIMEOUT_SECONDS'` (`600s`): se `attempts < max_attempts`, recoloca em `pending`; caso contrário, marca como `failed` (`error_code = 'worker_timeout'`).
4. **Política de Retry e Erros Não Recuperáveis:**
   - **Erros transitórios** (HTTP 429/5xx de LLM/embeddings, timeout de rede, indisponibilidade momentânea do Qdrant): voltam para `pending` com backoff exponencial `next_run_at = now() + (10s * 2^(attempts - 1))` + jitter até `max_attempts`.
   - **Erros definitivos (sem retry):** `budget_exceeded`, `insufficient_bibliography`, `corrupted_pdf`, `vlm_limit_exceeded`, `invalid_page_range` → vão diretamente para `failed`.
5. **Cancelamento Cooperativo:**
   - Entre páginas/batches de ingestão e entre questões geradas, o worker consulta `cancel_requested`. Se `true`, interrompe o processamento de forma limpa, atualiza o job para `cancelled` e limpa artefatos parciais inconsistentes (ex.: documento permanece `failed` ou status apropriado; simulado em geração volta para `failed` sem expor questões incompletas).

### 5.3. Notificações em Tempo Real (`LISTEN/NOTIFY` → SSE)
Para evitar abrir dezenas de conexões PostgreSQL quando o usuário mantém várias abas abertas (respeitando `max_connections=40`):

1. **Emissão no Worker (mesma transação da atualização do job):**
   - Sempre que o worker altera `status`, `progress_current`, `progress_total` ou `stage_message`, executa:
     ```sql
     SELECT pg_notify('scholia_job_events', :payload_json);
     ```
   - Payload compacto (< 1 KB — limite do Postgres é 8 KB): `{"job_id": "...", "owner_id": "...", "exam_id": "...", "job_type": "...", "status": "...", "progress_current": 12, "progress_total": 80, "stage_code": "parsing_pdf", "stage_message": "Extraindo página 12 de 80", "error_code": null}`.
2. **Broker In-Process na API FastAPI (`JobEventBroker`):**
   - Mantém **1 única conexão `psycopg` assíncrona** dedicada em `LISTEN scholia_job_events` durante o ciclo de vida (`lifespan`) da API, reconectando automaticamente se cair.
   - Faz *fan-out* dos eventos recebidos para `asyncio.Queue` registradas em memória por `job_id`.
3. **Resiliência na Conexão SSE (`GET /api/v1/jobs/{job_id}/events`):**
   - Ao conectar, consulta primeiro o estado atual do job no PostgreSQL e envia imediatamente o evento inicial `snapshot` (eliminando condição de corrida se o job já terminou antes do cliente abrir o `EventSource`).
   - Se o job já estiver em estado terminal (`ready`, `failed`, `cancelled`), encerra o stream imediatamente após o `snapshot`.
   - Emite comentários keep-alive `: ping\n\n` a cada `SSE_KEEPALIVE_SECONDS` (`15s`).
   - Revalida `owner_id` no handshake inicial (retornando `404` se o job não pertencer ao proprietário).
