# Scholia

[![CI](https://github.com/gauloish/scholia/actions/workflows/ci.yml/badge.svg)](https://github.com/gauloish/scholia/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/gauloish/scholia?label=release)](https://github.com/gauloish/scholia/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB.svg)](backend/pyproject.toml)
[![React 19](https://img.shields.io/badge/react-19%20%7C%20TypeScript-61DAFB.svg)](frontend/package.json)

**Scholia** *(em referência aos escólios — anotações e comentários críticos à margem de textos clássicos)* é uma aplicação web agêntica para preparação de alto rigor em provas, vestibulares, concursos públicos e certificações técnicas, desenvolvida sob **Spec-Driven Development (SDD)**.

A plataforma unifica quatro pilares interdependentes em um ciclo fechado de estudo verificável:

1. **Ementa / Edital (`Syllabus`):** importação assistida (com seleção de faixa de páginas) e árvore hierárquica editável de disciplinas, tópicos e subtópicos com validação anti-ciclo e limite de profundidade.
2. **Bibliografia (`Bibliography`):** acervo de livros, apostilas, legislação e artigos com deduplicação SHA-256 em dois níveis e preservação de obra, capítulo, seção e página para lastro factual.
3. **Provas Antigas (`Past Exams`):** extração atômica (1 questão completa por ponto vetorial) com suporte a gabarito embutido ou anexo (PDF/TXT/MD/CSV) e curadoria leve para calibração estilística (*few-shot*).
4. **Simulados com Escólios (`Simulations & Scholia`):** geração agêntica fundamentada estritamente na bibliografia indexada, revisão crítica automatizada, player com Markdown/LaTeX (KaTeX), correção comentada alternativa por alternativa e métricas hierárquicas por tópico.

---

## Princípios e Diferenciais de Engenharia

- **Política Estrita de Fundamentação (*Ground-Truth First*):** 100% das questões geradas exigem ao menos uma citação validada programaticamente e reforçada por trigger PostgreSQL (`BEFORE INSERT`) contra `document_chunks.id` do mesmo `exam_id`. Tópicos sem bibliografia ativa bloqueiam a geração (`422 insufficient_bibliography`).
- **Orçamento de Hardware Sem GPU:** empacotada para execução 100% local via Docker Compose com bind restrito a `127.0.0.1` e teto de **≤ 2,0 GB de RAM em repouso** e **≤ 3,5 GB em pico**, sem modelos neurais locais em PyTorch/ONNX.
- **Assincronismo Sem Serviços Extras:** fila persistente sobre PostgreSQL 17 (`SELECT ... FOR UPDATE SKIP LOCKED`), semáforo dedicado de ingestão (`WORKER_MAX_CONCURRENT_INGESTION_JOBS=1`), recuperação automática de jobs órfãos e streaming SSE via `LISTEN/NOTIFY` com conexão única por processo — dispensando Redis, Celery ou MinIO.
- **Contrato Único OpenAPI Sem Drift:** o schema OpenAPI 3.1 exportado do FastAPI gera automaticamente tipos, cliente HTTP e hooks TanStack Query em `frontend/src/api/generated/`, validado no CI.
- **CI Determinístico com Custo Zero (\$0):** toda a suíte de testes unitários e de integração roda sem chamadas reais a APIs de LLM/embeddings (com bloqueio global `autouse`), mantendo cobertura mínima de **≥ 80% no Backend** e **≥ 70% no Frontend**. Avaliações com APIs reais (DeepEval + Golden Dataset) ficam isoladas sob demanda (`task eval`).

---

## Arquitetura do Sistema

```mermaid
flowchart LR
    UI["Frontend SPA (React 19 + Vite)"] -->|REST / SSE| API["Backend API (FastAPI)"]
    API -->|JobEventBroker LISTEN| PG[("PostgreSQL 17")]
    API -->|SQLAlchemy 2.0 Async| PG
    API -->|StorageService CAS| FS[("Volume Local CAS")]
    API -.->|Consultas / Purge| QD[("Qdrant Hibrido")]
    WK["Worker Async (SKIP LOCKED)"] -->|Claim / Heartbeat / NOTIFY| PG
    WK -->|Leitura / Derivados| FS
    WK -->|Indexacao / Busca RRF| QD
    WK -->|LLMGateway / Embeddings| LLM["Provedores LLM (LiteLLM in-process)"]
```

### Stack Tecnológica

| Camada | Tecnologias Principais |
| :--- | :--- |
| **Backend** | Python 3.12 (`uv`), FastAPI, Pydantic v2, SQLAlchemy 2.0 async (`psycopg` v3), Alembic, Loguru, Ruff (`D` Google-style), `mypy --strict`, Pytest |
| **Persistência e Busca** | PostgreSQL 17 Alpine (relacional + fila `SKIP LOCKED` + `LISTEN/NOTIFY`), Qdrant (vetores densos + BM25 esparso com `Fusion.RRF`), Storage CAS atrás de `StorageService` |
| **Camada Agêntica e IA** | Agno, LiteLLM (*in-process*, roteamento por tiers `fast`/`strong`/`critic`/`vision`), governança de orçamento USD, cache determinístico em banco e DeepEval offline |
| **Frontend** | React 19, TypeScript (`strict`), Vite, React Router v7, Tailwind CSS v4, shadcn/ui, TanStack Query v5, React Hook Form + Zod, Markdown + KaTeX, `@hey-api/openapi-ts`, Biome, Vitest |

---

## Status do Desenvolvimento (MVP)

Todos os marcos do MVP planejados em [08-implementation-roadmap.md](docs/specs/08-implementation-roadmap.md) foram entregues em 19 PRs atômicas:

| Marco | Escopo | Progresso | Status |
| :--- | :--- | :---: | :--- |
| **M0** | Fundação, Infraestrutura Docker, Governança CI e `release-please` (`PR-01`–`PR-03`) | 3 / 3 | Concluído |
| **M1** | Jobs `SKIP LOCKED` + SSE `LISTEN/NOTIFY`, Exames, Ementa Hierárquica e Documentos/GC (`PR-04`–`PR-06`) | 3 / 3 | Concluído |
| **M2** | `LLMGateway`/Custos, Qdrant Híbrido, Parser Híbrido de PDF e Pipelines de Ingestão (`PR-07`–`PR-10`) | 4 / 4 | Concluído |
| **M3** | Workflow Agêntico Gerador/Crítico, Simulados com Escólios e Analytics Backend (`PR-11`–`PR-13`) | 3 / 3 | Concluído |
| **M4** | Interface Web Completa React SPA (Dashboard, Ementa, Acervo, Player, Escólios, Analytics) (`PR-14`–`PR-17`) | 4 / 4 | Concluído |
| **M5** | Suíte Offline DeepEval (Golden Dataset), Hardening E2E e Validação de RAM (`PR-18`–`PR-19`) | 2 / 2 | Concluído |

> **Evolução Pós-MVP:** novas funcionalidades fora do escopo inicial nascem como propostas incrementais em `docs/specs/changes/NNN-<slug>.md` e mantêm as especificações vivas `01`–`07` sempre sincronizadas com `main`.

---

## Início Rápido

### Pré-requisitos

- **Docker** e **Docker Compose** (execução completa da stack isolada).
- **uv** (Python 3.12), **pnpm 10** (Node.js 22+) e **pre-commit** (desenvolvimento local e checks).
- **[Task (`go-task`)](https://taskfile.dev/)** para os atalhos padronizados em [Taskfile.yml](Taskfile.yml).

### 1. Configuração e Execução com Docker Compose

```bash
# 1. Clone o repositório
git clone https://github.com/gauloish/scholia.git
cd scholia

# 2. Crie o arquivo .env a partir do template canônico
cp .env.example .env
# Edite .env definindo POSTGRES_PASSWORD e as chaves de API dos modelos ativos
# (ex.: OPENAI_API_KEY e GEMINI_API_KEY; ou ajuste EMBEDDING_MODEL/LLM_MODEL_* para um único provedor)

# 3. Suba toda a stack local (PostgreSQL, Qdrant, API com migrations automáticas, Worker e Frontend)
task up
```

> **Inicialização Automática (`RNF-06`):** o contêiner `backend` executa automaticamente `alembic upgrade head`, registra/valida `system_embedding_config` e verifica a collection híbrida do Qdrant antes de aceitar tráfego; o `worker` aguarda o healthcheck do `backend` antes de iniciar o polling.

### Variáveis Principais do `.env`

| Variável | Descrição | Padrão no `.env.example` |
| :--- | :--- | :--- |
| `POSTGRES_PASSWORD` | Senha obrigatória do PostgreSQL local (usada também na `DATABASE_URL`). | `change-me-local-postgres-password` |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY` | Chaves dos provedores referenciados pelos modelos ativos (validadas *fail-fast* no startup). | *(vazio — preencher conforme modelos escolhidos)* |
| `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS` | Modelo e dimensionalidade de embeddings (ex.: `openai/text-embedding-3-small` + `1536` ou `gemini/gemini-embedding-001` + `768`). | `openai/text-embedding-3-small` / `1536` |
| `LLM_MODEL_FAST` / `LLM_MODEL_STRONG` | Tiers de roteamento LiteLLM para extração/VLM (`fast`) e geração/crítica (`strong`). | `gemini/gemini-2.5-flash` / `gemini/gemini-2.5-pro` |
| `MAX_COST_USD_PER_JOB` / `MAX_DAILY_COST_USD` | Tetos rígidos de gasto em USD verificados antes de cada etapa no worker (`429 budget_exceeded`). | `1.00` / `5.00` |

### Serviços Locais (Bind `127.0.0.1`)

| Serviço | URL Local | Finalidade |
| :--- | :--- | :--- |
| **Frontend SPA** | `http://localhost:5173` | Interface web React (Vite dev server) |
| **Backend API (Swagger)** | `http://localhost:8000/docs` | Documentação interativa OpenAPI 3.1 (`/api/v1/...`) |
| **Health Check** | `http://localhost:8000/api/v1/health` | Diagnóstico de saúde da API, PostgreSQL, Qdrant e `embedding_config` |
| **Qdrant Dashboard** | `http://localhost:6333/dashboard` | Inspeção local da collection vetorial |

### Rotas da Interface Web (SPA)

| Rota | Funcionalidade |
| :--- | :--- |
| `/` | Dashboard de exames (criação, edição, exclusão e acesso rápido) |
| `/exams/:examId` | Visão geral do exame, estatísticas de acervo e atalhos |
| `/exams/:examId/syllabus` | Importação assistida de edital (`page_range`) e editor manual da árvore |
| `/exams/:examId/documents` | Central de bibliografia e provas antigas (deduplicação `409`, gabaritos e chunks) |
| `/exams/:examId/past-questions` | Curadoria leve de questões de provas antigas (filtros, edição e `is_active`) |
| `/exams/:examId/simulations/new` | Configurador de simulado com bloqueio visual de tópicos sem bibliografia |
| `/simulations/:simulationId/take` | Player com Markdown/KaTeX, marcação de revisão, temporizador e autosave |
| `/simulations/:simulationId/review` | Correção comentada alternativa por alternativa e escólios expansíveis |
| `/exams/:examId/analytics` | Histórico de simulados, rollup hierárquico por tópico e CTA para lacunas `< 60%` |
| `/costs` | Consumo diário UTC vs. teto, quebra por exame/agente/modelo e inspeção de traces |

### 2. Desenvolvimento Local e Qualidade

```bash
# Instale os hooks locais de pre-commit e commit-msg (Conventional Commits)
pre-commit install --hook-type pre-commit --hook-type commit-msg

# Instale as dependências locais de backend e frontend
uv --directory backend sync --locked --dev
pnpm --dir frontend install --frozen-lockfile

# Execute os checks estáticos, verificação de contrato OpenAPI e testes
task check
task openapi:check
task test
```

### Comandos Padronizados ([Taskfile.yml](Taskfile.yml))

| Comando | Finalidade |
| :--- | :--- |
| `task up` / `task down` | Sobe ou encerra os contêineres Docker preservando volumes persistentes. |
| `task logs` | Acompanha os logs de todos os serviços do Docker Compose. |
| `task migrate` | Aplica migrações Alembic pendentes (`alembic upgrade head`). |
| `task check` | Executa Ruff (lint/format/docstrings `D`), `mypy --strict`, Biome e `tsc --noEmit`. |
| `task format` | Aplica formatação automática no backend (Ruff) e frontend (Biome). |
| `task openapi:sync` | Exporta `backend/openapi.json` e regenera `frontend/src/api/generated/`. |
| `task openapi:check` | Falha se houver qualquer drift entre o FastAPI e o client TypeScript gerado. |
| `task test` | Executa Pytest (≥ 80% cobertura) e Vitest (≥ 70% cobertura) com custo \$0. |
| `task eval` | Executa manualmente a suíte offline DeepEval (`uv --group eval`) contra APIs reais (ver [backend/evals/README.md](backend/evals/README.md)). |

### Avaliações Offline de Qualidade de IA (`task eval`)

A qualidade de recuperação (`Recall@6 >= 0,85`) e geração (`Citation Faithfulness`, `Syllabus Alignment` e `Answer Uniqueness & Quality >= 0,90`) é avaliada sob demanda sobre o Golden Dataset sintético em `backend/evals/datasets/v1/` (PT-BR e EN-US) via `task eval`, salvando relatórios locais em `backend/evals/reports/` (gitignored). O grupo `eval` (`deepeval`) nunca é instalado no CI nem na imagem Docker de produção.

---

## Estrutura do Monorepo

```text
scholia/
├── AGENTS.md                        # Contrato operacional permanente e invariantes arquiteturais
├── LICENSE                          # Licença MIT
├── Taskfile.yml                     # Automação padronizada (check, test, openapi, docker)
├── docker-compose.yml               # Stack local completa (bind 127.0.0.1, mem_limit)
├── docs/specs/                      # Especificações vivas (01-08) — Single Source of Truth
├── backend/
│   ├── alembic/                     # Migrações PostgreSQL 17 (SQLAlchemy 2.0 async)
│   ├── scripts/export_openapi.py    # Exportador determinístico de OpenAPI 3.1
│   ├── src/scholia/
│   │   ├── core/                    # Config fail-fast, Loguru redaction, RFC 9457, Storage CAS
│   │   ├── db/                      # Engine async e modelos SQLAlchemy centralizados
│   │   ├── modules/                 # Monólito modular (exams, syllabus, documents, jobs, ...)
│   │   └── ai/                      # Fronteiras Protocol para LLM, embeddings, RAG e agentes
│   └── tests/                       # Fakes determinísticos, unitários e integração Postgres 17
└── frontend/
    └── src/
        ├── api/                     # Client RFC 9457 e código autogerado (@hey-api/openapi-ts)
        ├── app/                     # Shell React Router v7 e QueryClientProvider
        ├── components/              # Primitivos shadcn/ui e componentes compartilhados
        └── features/                # Módulos de UI por domínio
```

---

## Documentação e Especificações (Single Source of Truth)

Todas as decisões de produto, arquitetura, schema de banco, contratos REST/SSE e governança são versionadas e mantidas sincronizadas com a branch `main`:

- [AGENTS.md](AGENTS.md) — regras operacionais permanentes, política de idiomas e invariantes arquiteturais.
- [01 — Requisitos de Produto (PRD)](docs/specs/01-product-requirements.md) — escopo MVP vs. pós-MVP, requisitos `RF-01`–`RF-15` e `RNF-01`–`RNF-11`.
- [02 — Arquitetura do Sistema](docs/specs/02-system-architecture.md) — topologia Docker, orçamento de RAM, os 5 `Protocol`s e catálogo mestre `.env`.
- [03 — Dados, Storage e Assincronismo](docs/specs/03-data-storage-and-async.md) — DDL PostgreSQL, CAS + deduplicação 2 níveis, worker `SKIP LOCKED` e SSE `LISTEN/NOTIFY`.
- [04 — Contrato da API e Frontend](docs/specs/04-api-and-frontend-contract.md) — endpoints REST/SSE, erros RFC 9457, OpenAPI-TS e mapa de telas React.
- [05 — Ingestão Híbrida e RAG](docs/specs/05-ingestion-and-rag.md) — parser híbrido, triagem seletiva VLM, chunking e Qdrant híbrido (RRF).
- [06 — Arquitetura Agêntica e LLM Ops](docs/specs/06-agentic-architecture-and-llm-ops.md) — workflow Agno, loop Gerador/Crítico, `LLMGateway`, custos, cache e traces.
- [07 — Governança, CI/CD e Testes](docs/specs/07-engineering-governance-and-testing.md) — GitHub Flow, `release-please`, `code-docs`, fakes de teste e DeepEval.
- [08 — Roadmap do MVP](docs/specs/08-implementation-roadmap.md) — plano incremental de M0 a M5 em 19 PRs atômicas.

---

## Governança e Contribuição

- **Fluxo de Branches:** GitHub Flow sobre `main`, integrado via Pull Request com **Create a merge commit** (`--no-ff`) e preenchimento obrigatório do template [`.github/pull_request_template.md`](.github/pull_request_template.md).
- **Commits e Releases:** mensagens em inglês seguindo **Conventional Commits** com commits atômicos por camada; versionamento SemVer/ZeroVer e [CHANGELOG.md](CHANGELOG.md) automatizados via `release-please`.
- **Qualidade Obrigatória:** todas as PRs devem passar em `task check`, `task openapi:check` e `task test` no CI.

---

## Licença

Distribuído sob a licença **MIT**. Consulte o arquivo [LICENSE](LICENSE) para mais detalhes.
