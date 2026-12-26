# Scholia

Aplicação web agêntica para preparação em provas, vestibulares, concursos públicos e certificações técnicas orientada por **Spec-Driven Development (SDD)**.

O **Scholia** unifica quatro pilares em um ciclo fechado de estudo verificável:

1. **Ementa / Edital:** extração assistida e árvore hierárquica editável de disciplinas, tópicos e subtópicos.
2. **Bibliografia:** ingestão com deduplicação SHA-256 e preservação de obra, capítulo, seção e página para escólios rastreáveis.
3. **Provas Antigas:** extração atômica (1 questão completa por ponto vetorial) com suporte a gabarito embutido ou separado e curadoria leve.
4. **Simulados com Escólios:** geração agêntica fundamentada estritamente na bibliografia indexada, revisão crítica automatizada, correção comentada alternativa por alternativa e métricas de desempenho por tópico.

---

## Arquitetura e Stack Principal

- **Backend:** Python 3.12 (`uv`), FastAPI, Pydantic v2, SQLAlchemy 2.0 async (`psycopg` v3), Alembic, Agno, LiteLLM (*in-process*), PyMuPDF + `pdfplumber`, Loguru, Ruff (incluindo regras `D` Google-style), `mypy --strict` e Pytest.
- **Persistência e Assincronismo:** PostgreSQL 17 Alpine (relacional + fila de jobs `SKIP LOCKED` + `LISTEN/NOTIFY` → SSE), Qdrant local (collection única com busca híbrida denso + BM25 via RRF) e volume local CAS atrás de `StorageService`.
- **Frontend:** React 19, TypeScript (`strict`), Vite, React Router v7, Tailwind CSS v4, shadcn/ui, TanStack Query, React Hook Form + Zod, Markdown + KaTeX, `@hey-api/openapi-ts`, Biome e Vitest.
- **Execução Local Sem GPU:** empacotada via Docker Compose com bind em `127.0.0.1` e orçamento alvo de ≤ 2 GB RAM em repouso / ≤ 3,5 GB em pico.

---

## Pré-requisitos

- **Docker** e **Docker Compose** (execução da stack completa).
- **uv** (Python), **pnpm** (Node.js 22+) e **pre-commit** (desenvolvimento local).
- **[Task (`go-task`)](https://taskfile.dev/)** para executar os atalhos padronizados definidos em `Taskfile.yml`.

---

## Início Rápido

```bash
# 1. Crie o arquivo de variáveis locais a partir do template canônico
cp .env.example .env
# Preencha POSTGRES_PASSWORD e as chaves de API correspondentes aos modelos ativos

# 2. Instale os hooks locais de pre-commit e commit-msg
pre-commit install --hook-type pre-commit --hook-type commit-msg

# 3. Suba a stack local (a partir da PR-02)
task up
```

### Comandos Padronizados (`Taskfile.yml`)

| Comando | Finalidade |
| :--- | :--- |
| `task up` / `task down` | Sobe ou encerra os contêineres Docker locais mantendo volumes. |
| `task migrate` | Aplica migrações Alembic pendentes no PostgreSQL. |
| `task check` | Executa Ruff (lint/format/docstrings), `mypy --strict`, Biome e `tsc --noEmit`. |
| `task openapi:sync` | Exporta `openapi.json` do FastAPI e regenera o client TypeScript em `frontend/src/api/generated/`. |
| `task openapi:check` | Valida que não há drift entre o contrato FastAPI e o client TypeScript gerado. |
| `task test` | Executa as suítes determinísticas (\$0) de Backend (≥ 80% cobertura) e Frontend (≥ 70%). |
| `task eval` | Executa manualmente a suíte offline de avaliação de IA (DeepEval + Golden Dataset). |

---

## Documentação e Especificações (Single Source of Truth)

Todas as decisões arquiteturais, schemas, contratos e o plano de PRs do MVP estão versionados no repositório:

- [AGENTS.md](AGENTS.md) — contrato operacional permanente do repositório.
- [01 — Requisitos de Produto (PRD)](docs/specs/01-product-requirements.md)
- [02 — Arquitetura do Sistema e Catálogo `.env`](docs/specs/02-system-architecture.md)
- [03 — Modelo de Dados, Storage e Jobs/SSE](docs/specs/03-data-storage-and-async.md)
- [04 — Contrato REST/SSE, OpenAPI-TS e Frontend](docs/specs/04-api-and-frontend-contract.md)
- [05 — Ingestão de PDFs, Chunking e RAG no Qdrant](docs/specs/05-ingestion-and-rag.md)
- [06 — Camada Agêntica (Agno), LiteLLM e Observabilidade](docs/specs/06-agentic-architecture-and-llm-ops.md)
- [07 — Governança de Engenharia, CI/CD e Testes](docs/specs/07-engineering-governance-and-testing.md)
- [08 — Roadmap do MVP Orientado a PRs](docs/specs/08-implementation-roadmap.md)
