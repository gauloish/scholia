# 08 — Roadmap de Implementação do MVP (Orientado a PRs Atômicas)

> **Status:** Aprovado para MVP | **Escopo:** Quebra do MVP do **Scholia** em 6 marcos (M0–M5) e 19 Pull Requests atômicas aderentes a GitHub Flow, Conventional Commits e Spec-Driven Development, com mapeamento explícito de dependências, specs de referência, critérios de conclusão e matriz de rastreabilidade de todos os requisitos (`RF-01`–`RF-15` e `RNF-01`–`RNF-11`).

---

## 1. Visão Geral dos Marcos e Grafo de Dependências

Cada marco entrega um incremento coeso, compilável e 100% verificado pelo CI. A partir da **PR-01**, toda PR subsequente já entra sob proteção completa dos gates de CI (`pr-governance`, `backend-quality`, `frontend-quality`, `openapi-drift`, `backend-tests`, `frontend-tests`).

```mermaid
flowchart LR
    M0["M0 Fundacao, Infra e CI (PR-01 a PR-03)"] --> M1["M1 Dominio Core e Jobs SSE (PR-04 a PR-06)"]
    M1 --> M2["M2 IA Base, Ingestao e Qdrant (PR-07 a PR-10)"]
    M2 --> M3["M3 Agentes, Simulados e Analytics BE (PR-11 a PR-13)"]
    M1 --> M4A["M4 Frontend Core e Acervo (PR-14 a PR-15)"]
    M3 --> M4B["M4 Frontend Simulados e Analytics (PR-16 a PR-17)"]
    M4A --> M4B
    M3 --> M5["M5 Evals Offline e Hardening MVP (PR-18 a PR-19)"]
    M4B --> M5
```

---

## 2. Definição de Pronto (DoD) Obrigatória em Toda PR

Nenhuma PR deste roadmap é considerada concluída sem cumprir integralmente todos os itens abaixo:

1. **Branch e Commits:** criada a partir de `main` atualizada (`feat/*`, `build/*`, `chore/*`, `test/*`), commits atômicos em inglês seguindo Conventional Commits, sem edição manual de versões (`release-please` gerencia `pyproject.toml`, `package.json` e `CHANGELOG.md`).
2. **Documentação de Código (`code-docs`):** 100% dos módulos, classes, protocolos, funções e métodos públicos Python documentados em PEP 257 + Google Style + PEP 484 (validado por Ruff `D` + `mypy --strict`); símbolos exportados TypeScript/React documentados em JSDoc/TSDoc.
3. **Contrato Único OpenAPI:** sempre que houver alteração em rotas ou schemas FastAPI, `task openapi:sync` foi executado e `task openapi:check` passa com zero drift.
4. **Validação Local e CI (\$0):** `task check` e `task test` passam integralmente sem chamadas reais a LLMs, respeitando cobertura **≥ 80% no Backend** e **≥ 70% no Frontend**.
5. **PR Template:** corpo da PR preenche todas as 5 seções obrigatórias de `.github/pull_request_template.md`, referenciando o ID da PR neste roadmap e as specs consultadas.

---

## 3. Detalhamento por Marco e Pull Requests Atômicas

### Marco M0 — Fundação, Infraestrutura Local e Governança CI

| PR | Título (Conventional Commit) e Branch | Escopo Fechado e Entregáveis | Specs de Referência | Dep. | Testes e Critérios de Validação |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **PR-01** | `chore(repo): bootstrap monorepo governance, ci workflows and release-please`<br>Branch: `chore/repo-governance` | Criar `.gitignore`, `.env.example`, `README.md`, `Taskfile.yml`, `.pre-commit-config.yaml`, `.github/pull_request_template.md`, `.github/workflows/ci.yml`, `.github/workflows/release-please.yml`, `release-please-config.json`, `.release-please-manifest.json` e `docs/specs/changes/.gitkeep`. | `02` (§3, §7), `07` (§1, §2, §5, §6), `AGENTS.md` | — | Validação de sintaxe dos workflows/YAML; checagem do script validador de PR Template (incluindo isenção para `autorelease: pending`); `pre-commit` validando Conventional Commits localmente. |
| **PR-02** | `build(infra): scaffold backend, frontend, docker compose and openapi pipeline`<br>Branch: `build/stack-scaffold` | Estruturar `backend/` (`pyproject.toml` com `uv`, FastAPI, Ruff `D`, `mypy --strict`, Pytest, dependency group `eval`; `Dockerfile`; `main.py`; `core/{config,logging,errors,auth}.py`; `GET /api/v1/health`; `scripts/export_openapi.py`), `frontend/` (Vite, React 19, TS strict, Tailwind v4, shadcn/ui, Biome, Vitest, `@hey-api/openapi-ts`) e `docker-compose.yml` com bind `127.0.0.1` e `mem_limit`. | `02` (§1–§4, §6–§7), `04` (§1, §2.1, §4.1), `06` (§5.1), `07` (§3, §6) | PR-01 | Testes unitários de `config.py` (fail-fast de provedores), redaction de segredos no Loguru e envelope RFC 9457; teste de `GET /api/v1/health`; `task check`, `task openapi:check` e `docker compose config` verdes. |
| **PR-03** | `feat(db): configure postgresql async session, alembic baseline schema and storage service`<br>Branch: `feat/db-and-storage` | Implementar `scholia/db/{base,session}.py`, os 15 modelos SQLAlchemy + tabelas associativas (`chunk_topics`, `past_question_topics`), migration Alembic inicial (com `naming_convention`, índice parcial `ix_jobs_claimable` e trigger `BEFORE INSERT` de `question_citations`), `StorageService` Protocol + `LocalFilesystemStorage` (CAS atômico + anti-path-traversal), `InMemoryStorageService` e fixture global `autouse` bloqueando rede LLM em `tests/conftest.py`. | `02` (§5.1), `03` (§1–§4), `07` (§7.2) | PR-02 | Teste de integração aplicando `alembic upgrade head` e `downgrade base` contra `postgres:17-alpine`; testes unitários/integração do trigger `question_citations` (rejeita `chunk_id` nulo ou de outro `exam_id`), escrita atômica CAS e bloqueio de path traversal. |

---

### Marco M1 — Domínio Core, Exames, Ementa e Engine de Jobs/SSE

| PR | Título (Conventional Commit) e Branch | Escopo Fechado e Entregáveis | Specs de Referência | Dep. | Testes e Critérios de Validação |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **PR-04** | `feat(jobs): implement postgres skip-locked worker, job api and listen-notify sse`<br>Branch: `feat/jobs-worker-sse` | Implementar `modules/jobs/` (repository, service, router REST `GET /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/cancel`, `GET /jobs/{id}/traces`, `GET /jobs/{id}/events` SSE via `JobEventBroker` com 1 conexão `LISTEN scholia_job_events`) e `worker.py` (claim `SKIP LOCKED`, semáforo `WORKER_MAX_CONCURRENT_INGESTION_JOBS=1`, heartbeat, stale-lock recovery, retry com backoff exponencial e cancelamento cooperativo). | `03` (§5), `04` (§2.8), `02` (§7) | PR-03 | Testes de integração com Postgres real: claim concorrente sem duplicidade (`SKIP LOCKED`), recuperação de job órfão após expiração de heartbeat, backoff em falha transitória, cancelamento cooperativo e entrega de eventos `snapshot` + `progress` + `ready` via SSE. |
| **PR-05** | `feat(exams): implement exams crud and hierarchical syllabus tree api`<br>Branch: `feat/exams-syllabus-api` | Implementar `modules/exams/` (CRUD completo filtrado por `owner_id`, regras de pontuação e idioma `exam.language`, deleção com limpeza em cascata) e `modules/syllabus/` (árvore aninhada com `direct_chunk_count`/`total_chunk_count`/`past_question_count`, CRUD manual de tópicos, validação anti-ciclo, `depth <= 6` e `POST /syllabus/reorder`). Atualizar OpenAPI. | `01` (`RF-01`, `RF-03`), `03` (§3.1–§3.2), `04` (§2.2–§2.3, §3) | PR-03 | Testes de integração de CRUD de exames, isolamento por `owner_id`, árvore hierárquica com ordenação, bloqueio de movimento cíclico (`400 invalid_state_transition`), limite de profundidade e `task openapi:check`. |
| **PR-06** | `feat(documents): implement multipart upload, two-level sha256 deduplication and document lifecycle`<br>Branch: `feat/documents-lifecycle` | Implementar `modules/documents/` (`GET/POST/PATCH/DELETE`, `GET .../chunks`, `POST .../reprocess`), validação MIME/tamanho (`413`, `415`), deduplicação 2 níveis (`stored_files` global + `409 duplicate_document_in_exam` em `(exam_id, sha256)`), suporte a `page_range`, `answer_key_file` e `answer_key_text`, enfileiramento `202 Accepted` dos jobs `ingest_*` e GC seguro de blobs órfãos na exclusão. Atualizar OpenAPI. | `01` (`RF-04`, `RF-06`, `RF-08`), `03` (§3.3–§3.4, §4.2), `04` (§1.1, §2.4) | PR-04, PR-05 | Testes de integração cobrindo: upload duplicado no mesmo exame (`409`), mesmo PDF em dois exames distintos compartilhando 1 blob físico, exclusão de um exame preservando o blob do outro e exclusão do último removendo o arquivo físico do storage. |

---

### Marco M2 — Camada de IA Base, Ingestão Híbrida e RAG no Qdrant

| PR | Título (Conventional Commit) e Branch | Escopo Fechado e Entregáveis | Specs de Referência | Dep. | Testes e Critérios de Validação |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **PR-07** | `feat(ai): implement litellm gateway, cost governance, response cache and traces`<br>Branch: `feat/litellm-gateway` | Implementar `ai/llm/` (`LLMGateway` Protocol, `LiteLLMGateway` in-process com 4 tiers `fast`/`strong`/`critic`/`vision`, structured output + 1 retry de reparo JSON, retries/timeout, `llm_response_cache`, `check_budget` para `MAX_COST_USD_PER_JOB` e `MAX_DAILY_COST_USD`, ledger `llm_usage_logs`), persistência + rotina de retenção de `agent_execution_traces` (`TRACE_RETENTION_DAYS`) e `FakeLLMGateway` em `tests/fakes/`. | `02` (§5.5), `03` (§3.8), `06` (§4, §5.2), `07` (§7.2) | PR-03 | Testes unitários/integração com `litellm` mockado: resolução de tiers/fallbacks, cache hit zerando custo no ledger, disparo de `BudgetExceededError` antes de chamada paga, retry em `429` e limpeza de `raw_prompt_messages` expirados. |
| **PR-08** | `feat(rag): implement embeddings service, bm25 sparse encoder and qdrant hybrid store`<br>Branch: `feat/qdrant-hybrid-rag` | Implementar `ai/embeddings/` (`EmbeddingService`, `LiteLLMEmbeddingService`, `SparseBM25Encoder` sem GPU), `ai/retrieval/` (`VectorStore`, `QdrantVectorStore` collection `scholia_knowledge` com `dense` + `sparse` `Modifier.IDF`, `is_tenant=True`, `on_disk_payload=True`, `Fusion.RRF`, `Retriever` com diversidade de página), guard `system_embedding_config` (`503 embedding_config_mismatch`), `POST /api/v1/system/reindex-embeddings` e `FakeEmbeddingService`. Conectar purge Qdrant nas exclusões de exame/documento/tópico. | `01` (`RNF-08`), `02` (§5.3–§5.4), `05` (§4, §5), `07` (§7.2) | PR-04, PR-05, PR-06, PR-07 | Testes contra `QdrantClient(":memory:")`: isolamento estrito por `owner_id`/`exam_id`, superioridade lexical de termos exatos (*"Art. 37, § 6º"*) no RRF híbrido, diversidade máx. 3 chunks/página, detecção de mismatch no startup e execução do job `reindex_embeddings`. |
| **PR-09** | `feat(ingestion): implement hybrid pdf parser with triage and selective vlm fallback`<br>Branch: `feat/hybrid-pdf-parser` | Implementar `modules/ingestion/parsers/` (`DocumentParser`, `HybridDocumentParser` com PyMuPDF streaming multi-coluna + extração de TOC + `pdfplumber` para tabelas densas + extração seletiva de figuras derivadas, parser MD/TXT, triagem determinística T1/T2/T3 e fallback multimodal VLM via `LLMGateway.extract_from_image` com cache por `sha256(png)` e abort `vlm_limit_exceeded` para PDFs ≥ 70% escaneados). | `01` (`RNF-01`), `02` (§5.2), `05` (§1, §2) | PR-07 | Testes unitários com fixtures PDF sintéticas geradas por PyMuPDF em memória (multi-coluna, tabela densa, TOC, página escaneada/imagem, glifos CID): valida filtro `page_range`, acionamento exato de T1/T2/T3, limite `MAX_VLM_PAGES_PER_DOC` e cache hit de PNG. |
| **PR-10** | `feat(ingestion): implement syllabus, bibliography and past-exam ingestion pipelines`<br>Branch: `feat/ingestion-pipelines` | Implementar agentes Agno `SyllabusExtractorAgent` e `PastQuestionExtractorAgent` (`prompts/v1/`), chunker *structure-aware* (400–600 tokens, overlap 60–80 sem cruzar capítulo, proteção de tabelas/LaTeX), `AnswerKeyParser`, segmentador de provas com propagação de texto-base compartilhado, os 3 handlers de worker (`ingest_syllabus`, `ingest_bibliography`, `ingest_past_exam` com auto-mapeamento de tópicos e 1 ponto = 1 questão) e API de curadoria leve `modules/past_questions/` (`RF-07`, sincronizando edições e `is_active` no Qdrant). Atualizar OpenAPI. | `01` (`RF-02`, `RF-05`–`RF-07`), `04` (§2.5), `05` (§3), `06` (§2.1–§2.2) | PR-08, PR-09 | Testes unitários do chunker (limites de token, preservação de capítulo/página, tabelas atômicas) e `AnswerKeyParser` (Certo/Errado, A–E, anulada); testes de integração ponta a ponta dos 3 pipelines com `FakeLLMGateway` + `QdrantClient(":memory:")` + Postgres, validando curadoria `PATCH /past-questions/{id}` refletida no Qdrant. |

---

### Marco M3 — Workflow Agêntico de Simulados, Escólios e Analytics Backend

| PR | Título (Conventional Commit) e Branch | Escopo Fechado e Entregáveis | Specs de Referência | Dep. | Testes e Critérios de Validação |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **PR-11** | `feat(agents): implement question generator, critic workflow and programmatic validator`<br>Branch: `feat/agentic-generation-workflow` | Implementar `QuestionGeneratorAgent`, `QuestionCriticAgent` (`prompts/v1/` com injeção de `exam.language`), `ProgrammaticQuestionValidator` (validação `chunk_id` no DB/exam, sobreposição lexical `quoted_excerpt >= 60%`, cardinalidade/gabarito, bloqueio de referência visual órfã e Jaccard `< 0.75`) e `SimulationGenerationWorkflow` (distribuição balanceada de tópicos e dificuldade `mixed`, `MAX_REFINEMENT_ROUNDS = 2`, fallback de re-retrieval, teto global `N * 4`, traces completos). | `01` (`RF-10`, `RNF-02`), `06` (§1, §2.3–§2.4, §3) | PR-08, PR-10 | Testes unitários cobrindo todas as regras do `ProgrammaticQuestionValidator` (incluindo tentativa de texto fabricado com `chunk_id` real); testes de workflow com `FakeLLMGateway` validando aprovação direta, reprovação + refinamento bem-sucedido na rodada 2, fallback de re-retrieval e abort limpo em `budget_exceeded`. |
| **PR-12** | `feat(simulations): implement simulation lifecycle, scoring engine and scholia projection api`<br>Branch: `feat/simulations-api` | Implementar `modules/simulations/` (`scoring.py` para múltipla escolha e certo/errado com penalidade/em branco; pré-validação `422 insufficient_bibliography` cobrindo subárvores de tópicos; `GET/POST/DELETE`, `start`, `PUT answers` idempotente, `submit` imutável; projeção sensível ao estado em `GET /simulations/{id}` omitindo gabarito/escólios antes de `completed`; handler `generate_simulation` no worker persistindo `simulation_questions` + `question_citations` com snapshots). Atualizar OpenAPI. | `01` (§3.2, `RF-09`–`RF-12`), `03` (§3.7), `04` (§2.6, §3) | PR-11 | Testes unitários exaustivos de `scoring.py` (penalidade Cebraspe, nota bruta negativa com `net_score = 0`, brancos); testes de integração validando `422 insufficient_bibliography`, ausência de gabarito em `GET` durante `in_progress`, imutabilidade pós-`submit` e preservação do escólio mesmo após excluir o livro original. |
| **PR-13** | `feat(analytics): implement syllabus topic performance rollup and llm usage analytics api`<br>Branch: `feat/analytics-api` | Implementar `modules/analytics/`: `GET /api/v1/exams/{exam_id}/analytics/topics` (query recursiva com métricas diretas e rollup hierárquico por nó da ementa + cobertura bibliográfica) e `GET /api/v1/analytics/llm-usage` (gasto diário UTC vs. `MAX_DAILY_COST_USD`, totais por exame, quebra por `agent_role`/`model` e taxa de acerto do cache). Atualizar OpenAPI. | `01` (`RF-13`, `RF-14`), `04` (§2.7) | PR-12 | Testes de integração com múltiplos simulados e árvore de 3 níveis validando somatórios diretos e rollup em nós pai, além de agregação exata de `llm_usage_logs` (incluindo entradas com `cached = true`). |

---

### Marco M4 — Frontend React SPA Completo

| PR | Título (Conventional Commit) e Branch | Escopo Fechado e Entregáveis | Specs de Referência | Dep. | Testes e Critérios de Validação |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **PR-14** | `feat(frontend): build app shell, shared markdown-katex renderer, sse job drawer and exams dashboard`<br>Branch: `feat/frontend-core-exams` | Implementar shell de navegação (React Router v7), client RFC 9457 (`src/api/client.ts`), `<MarkdownMathRenderer />` (Markdown + GFM + KaTeX sem `rehype-raw`), hook `useJobEvents` (`src/lib/sse.ts`) + `<JobProgressDrawer />` global (com reconexão, cancelamento e invalidação automática de TanStack Query), dashboard de exames (`/`) e visão geral (`/exams/:examId`). | `02` (§4.2), `04` (§4.2, §5) | PR-05, PR-06 | Testes Vitest + RTL: renderização de fórmulas LaTeX/tabelas e neutralização de HTML malicioso no `<MarkdownMathRenderer />`, fluxo SSE `snapshot → progress → ready` invalidando cache, criação/edição/exclusão de exame via formulário Zod. |
| **PR-15** | `feat(frontend): build syllabus tree editor, documents hub and past questions curation ui`<br>Branch: `feat/frontend-syllabus-documents` | Implementar `/exams/:examId/syllabus` (upload de edital com `page_range` + `<SyllabusTreeEditor />` com CRUD, movimentação, reordenação e badges de cobertura bibliográfica), `/exams/:examId/documents` (upload multipart com deduplicação `409`, gabarito separado/colado para provas antigas, tabela de status e modal de chunks) e `/exams/:examId/past-questions` (filtros, edição rápida e toggle `is_active`). | `01` (`RF-02`–`RF-07`), `04` (§5.1) | PR-10, PR-14 | Testes Vitest + RTL cobrindo edição de árvore da ementa, tratamento de erro `409 duplicate_document_in_exam`, envio de prova antiga com gabarito anexo e toggle `is_active` em `past-questions`. |
| **PR-16** | `feat(frontend): build simulation configurator, player and scholia review screens`<br>Branch: `feat/frontend-simulations` | Implementar `/exams/:examId/simulations/new` (seletor em árvore desabilitando nós sem bibliografia com link para `/documents` + tratamento de `422`/`429`), `/simulations/:simulationId/take` (player completo com `<MarkdownMathRenderer />`, navegação lateral, marcação de revisão, cronômetro opcional, autosave e submissão) e `/simulations/:simulationId/review` (placar detalhado, filtros e `<ScholiaCitationCard />` expansível com obra, capítulo, página e trecho literal). | `01` (`RF-09`–`RF-12`), `04` (§5.1–§5.2) | PR-12, PR-15 | Testes Vitest + RTL cobrindo bloqueio visual de tópico descoberto, autosave e submissão no player (múltipla escolha e certo/errado com em branco) e expansão de citações verificáveis na tela de revisão. |
| **PR-17** | `feat(frontend): build topic analytics dashboard, llm cost panel and job traces viewer`<br>Branch: `feat/frontend-analytics-costs` | Implementar `/exams/:examId/analytics` (histórico de simulados, árvore de desempenho com barras de acurácia, rollup nos nós pai, destaque `< 60%` e CTA *"Gerar simulado focado nas lacunas"* pré-preenchendo o configurador) e `/costs` (barra de consumo diário UTC vs. `MAX_DAILY_COST_USD`, gráficos/tabelas por exame/agente/modelo, histórico de jobs com visualização de `traces` e banner global para `503 embedding_config_mismatch`). | `01` (`RF-13`–`RF-15`), `04` (§5.1–§5.2) | PR-13, PR-16 | Testes Vitest + RTL cobrindo renderização hierárquica de acurácia, navegação do CTA de lacunas para `/simulations/new`, visualização de custos/traces e banner de reindexação de embeddings. |

---

### Marco M5 — Evals Offline, Hardening do MVP e Validação Final

| PR | Título (Conventional Commit) e Branch | Escopo Fechado e Entregáveis | Specs de Referência | Dep. | Testes e Critérios de Validação |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **PR-18** | `test(evals): add synthetic golden dataset and offline deepeval quality suite`<br>Branch: `test/offline-deepeval-suite` | Criar Golden Dataset sintético versionado em `backend/evals/datasets/v1/` (PT-BR + EN-US), implementar `backend/evals/test_rag_and_generation.py` (4 métricas DeepEval: *Citation Faithfulness*, *Syllabus Alignment*, *Answer Uniqueness*, *Retrieval Recall@6*), gerador de relatório JSON/Markdown em `backend/evals/reports/` e comando `task eval` usando exclusivamente `uv --group eval`. | `07` (§8) | PR-12 | Execução manual supervisionada de `task eval` contra API real verificando geração do relatório e calibração de prompts `v1`; confirmação no CI de que `evals/` não é coletado pelo `task test` (\$0) nem instalado no `Dockerfile`. |
| **PR-19** | `test(e2e): verify mvp acceptance criteria, ram budget and release readiness`<br>Branch: `test/mvp-hardening` | Adicionar suíte de integração ponta a ponta no Backend cobrindo toda a jornada `RF-01` → `RF-15` (exame → ementa → bibliografia → prova antiga → simulado → submissão → escólios → métricas → exclusão/GC), validar `docker compose up --build` em ambiente limpo medindo RAM via `docker stats` (confirmando **RNF-01**: ≤ 2 GB idle / ≤ 3,5 GB pico), revisar `README.md` final com guia de setup e checar prontidão da primeira release automatizada via `release-please`. | `01` (todos RF/RNF), `02` (§2), `07` (§1.2, §6) | PR-17, PR-18 | 100% dos checks CI verdes (`task check`, `task openapi:check`, `task test` com cobertura ≥ 80% BE / ≥ 70% FE); evidência de RAM dentro do orçamento em `docker stats`; jornada completa verificada manualmente no navegador local. |

---

## 4. Matriz de Rastreabilidade Completa (Requisitos ↔ PRs)

Garante que 100% dos requisitos definidos em [01-product-requirements.md](01-product-requirements.md) estejam atribuídos a PRs verificáveis do MVP:

| Requisito | PR(s) Responsáveis | Validação Principal |
| :--- | :--- | :--- |
| `RF-01` (CRUD de Exames) | PR-05, PR-08, PR-14, PR-19 | Integração API + purge Qdrant/GC + testes UI |
| `RF-02` (Importação de Ementa com `page_range`) | PR-06, PR-09, PR-10, PR-15 | Pipeline `ingest_syllabus` + filtro `page_range` |
| `RF-03` (Edição Manual da Árvore da Ementa) | PR-05, PR-08, PR-15 | Anti-ciclo, `reorder`, sincronização Qdrant + UI |
| `RF-04` (Bibliografia + Deduplicação 2 Níveis) | PR-03, PR-06, PR-15 | `409` mesmo exame + reuso blob entre exames |
| `RF-05` (Indexação de Chunks para Escólios) | PR-08, PR-10, PR-15 | Dual storage Postgres + Qdrant + auto-mapeamento |
| `RF-06` (Provas Antigas + Gabarito Separado) | PR-06, PR-09, PR-10, PR-15 | `AnswerKeyParser` + 1 ponto = 1 questão completa |
| `RF-07` (Curadoria Leve de Provas Antigas) | PR-10, PR-15 | `PATCH /past-questions/{id}` + sync `is_active` Qdrant |
| `RF-08` (Jobs Assíncronos + SSE + Cancelamento) | PR-04, PR-14 | `SKIP LOCKED`, `LISTEN/NOTIFY`, reconexão SSE |
| `RF-09` (Pré-validação Bibliográfica do Simulado) | PR-12, PR-16 | Bloqueio `422 insufficient_bibliography` BE + FE |
| `RF-10` (Geração Agêntica + Crítico + Validação) | PR-11, PR-12, PR-18 | `ProgrammaticQuestionValidator`, loop `<= 2`, DeepEval |
| `RF-11` (Player de Simulado Markdown/KaTeX) | PR-12, PR-14, PR-16 | Projeção sem gabarito, autosave, `submit` imutável |
| `RF-12` (Correção Detalhada com Escólios) | PR-03, PR-12, PR-16 | Trigger `question_citations`, snapshots, `<ScholiaCitationCard />` |
| `RF-13` (Histórico e Métricas por Tópico) | PR-13, PR-17 | Rollup recursivo hierárquico + destaque `< 60%` |
| `RF-14` (Resumo de Consumo e Custos LLM) | PR-07, PR-13, PR-17 | Ledger `llm_usage_logs` + painel `/costs` |
| `RF-15` (Inspeção de Traces Agênticos) | PR-04, PR-07, PR-11, PR-17 | `GET /jobs/{id}/traces` + retenção 30 dias |
| `RNF-01` (RAM ≤ 2 GB idle / ≤ 3,5 GB pico) | PR-02, PR-04, PR-09, PR-19 | `mem_limit`, semáforo ingestão `= 1`, `docker stats` |
| `RNF-02` (100% Escólios Verificáveis) | PR-03, PR-11, PR-12, PR-18 | Trigger PostgreSQL + sobreposição `>= 60%` + Faithfulness |
| `RNF-03` / `RNF-04` (Resiliência Async & Latência) | PR-04, PR-05, PR-06, PR-12 | Resposta `202` rápida + índices SQL compostos |
| `RNF-05` (Hard Caps de Custo LLM) | PR-07, PR-11, PR-12 | `BudgetExceededError` + `429 budget_exceeded` |
| `RNF-06` (Reprodutibilidade via Docker Compose) | PR-01, PR-02, PR-03, PR-19 | `docker compose up --build` limpo + migrations auto |
| `RNF-07` (Segurança, Bind `127.0.0.1` e Redaction) | PR-02, PR-03, PR-07, PR-14 | Redaction Loguru, CORS restrito, sem `rehype-raw` |
| `RNF-08` (Guard de Modelo/Dimensão Embeddings) | PR-03, PR-08, PR-17 | `system_embedding_config` + `503` + `reindex-embeddings` |
| `RNF-09` (CI Determinístico \$0 + Cobertura) | PR-01, PR-02, PR-03, PR-07, PR-08 | Bloqueio `autouse` de rede LLM + cov ≥ 80% BE / ≥ 70% FE |
| `RNF-10` (Contrato Único OpenAPI Sem Drift) | PR-02, PR-05, PR-06, PR-10, PR-12, PR-13 | `task openapi:check` obrigatório no CI |
| `RNF-11` (Preparação Multiusuário `owner_id`) | PR-02, PR-03, PR-05, PR-08 | Filtro `owner_id` obrigatório em SQL e Qdrant |

---

## 5. Próximo Passo Após Aprovação do Roadmap

Com o conjunto completo `AGENTS.md` + `docs/specs/01`–`08` aprovado:
1. Consolidar o baseline de especificações em commit inicial local (`docs(specs): establish complete SDD baseline and roadmap for MVP`) conforme GitHub Flow.
2. Abrir a branch `chore/repo-governance` para iniciar a execução pela **PR-01**.
3. Após encerrar a **PR-19** (conclusão do MVP), toda evolução futura passará a seguir o fluxo pós-MVP em `docs/specs/changes/NNN-<slug>.md` descrito em [07-engineering-governance-and-testing.md](07-engineering-governance-and-testing.md#4-fluxo-sdd-no-pós-mvp-docsspecschanges).
