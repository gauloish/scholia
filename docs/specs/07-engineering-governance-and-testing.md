# 07 — Governança de Engenharia, CI/CD, Documentação de Código e Testes

> **Status:** Aprovado para MVP | **Escopo:** GitHub Flow, Conventional Commits, Versionamento Automático (`release-please`), PR Template Oficial, Documentação Obrigatória de Código (`code-docs`), Fluxo SDD Pós-MVP (`docs/specs/changes/`), `Taskfile.yml`, `pre-commit`, Pipeline CI Determinístico (\$0) e Suíte Offline de Evals (DeepEval).
> **Referências:** Regras operacionais permanentes em [AGENTS.md](../../AGENTS.md); requisitos de qualidade em [01-product-requirements.md](01-product-requirements.md#5-requisitos-não-funcionais-rnf).

---

## 1. Governança Git, Branching e Versionamento Automático

### 1.1. GitHub Flow e Conventional Commits
- **Branch Única Permanente:** apenas `main` (protegida contra push direto e exigindo status checks verdes no CI).
- **Branches de Trabalho:** curtas e focadas, criadas sempre a partir de `main`:
  - `feat/<scope>` — novas funcionalidades
  - `fix/<scope>` — correções de bugs
  - `docs/<scope>` — especificações, guias e `README`
  - `refactor/<scope>` — refatoração sem mudança de comportamento externo
  - `test/<scope>` — ampliação de testes ou evals
  - `chore/<scope>` / `ci/<scope>` — automação, dependências e workflows
- **Commits Atômicos, Granularidade e Conventional Commits (em inglês):**
  - Formato obrigatório: `<type>(<scope>): <imperative description>` (ou `<type>(<scope>)!: ...` para *breaking changes*), sujeito com no máximo **72 caracteres**, sem ponto final.
  - Tipos permitidos: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`.
  - **Critérios de granularidade atômica dentro de cada PR:**
    1. **Uma responsabilidade técnica por commit:** nunca misturar no mesmo commit responsabilidades independentes (ex.: scaffold de Backend + Frontend + Docker Compose; ou migration de banco + implementação de UI; ou refatoração estrutural + nova feature).
    2. **Testes junto da unidade testada:** cada commit funcional ou estrutural carrega os testes unitários/de integração que validam aquela unidade, mantendo todo commit intermediário da branch compilável, verde e seguro para `git bisect` e `git revert`.
    3. **Preservação na `main` via Merge Commit:** como cada PR é integrada por *Create a merge commit*, todos os commits atômicos permanecem acessíveis no histórico real da `main`, garantindo rastreabilidade fina, `git bisect`, `git revert` cirúrgico e visão de fronteiras de PR via `git log --first-parent`.
  - **Estratégia de Merge no GitHub:** padrão obrigatório **Create a merge commit** (`--no-ff`) para preservar integralmente a história atômica dos commits e o agrupamento por PR (evitar *Squash and merge*, que descarta a granularidade dos commits originais). Tanto o CI (`validate_commit_msg.py --allow-merge`) quanto o `release-please` operam nativamente com merge commits.
- **Restrição Operacional para Agentes de IA:** proibição absoluta de executar `git push` (commits permanecem sempre locais para revisão humana).

### 1.2. Versionamento Automático SemVer / ZeroVer (`release-please`)
O versionamento é 100% automatizado no GitHub via **`googleapis/release-please-action`** com **versão única unificada** para o monorepo, garantindo sincronia entre `CHANGELOG.md`, `backend/pyproject.toml`, `backend/uv.lock`, `backend/openapi.json` e `frontend/package.json` sem jamais quebrar *branch protection* em `main`.

- **Configuração Canônica (`release-please-config.json`):**
  ```json
  {
    "$schema": "https://raw.githubusercontent.com/googleapis/release-please/main/schemas/config.json",
    "release-type": "simple",
    "bump-minor-pre-major": true,
    "bump-patch-for-minor-pre-major": false,
    "packages": {
      ".": {
        "package-name": "scholia",
        "changelog-path": "CHANGELOG.md",
        "extra-files": [
          { "type": "toml", "path": "backend/pyproject.toml", "jsonpath": "$.project.version" },
          {
            "type": "toml",
            "path": "backend/uv.lock",
            "jsonpath": "$.package[?(@.name.value=='scholia')].version"
          },
          { "type": "json", "path": "backend/openapi.json", "jsonpath": "$.info.version" },
          { "type": "json", "path": "frontend/package.json", "jsonpath": "$.version" }
        ]
      }
    }
  }
  ```
- **Manifesto Inicial (`.release-please-manifest.json`):** `{ ".": "0.1.0" }`.
- **Regras de Incremento:**
  - Durante o MVP / fase local (`0.y.z` — ZeroVer): `feat:` e `feat!:` incrementam `minor` (`0.1.0 → 0.2.0`), `fix:` incrementa `patch` (`0.1.0 → 0.1.1`). Isso impede salto acidental para `v1.0.0` antes do fechamento intencional do MVP.
  - **Promoção para `v1.0.0`:** realizada explicitamente pelo mantenedor por meio do footer `Release-As: 1.0.0` na PR/commit de marco estável. A partir da `1.0.0`, `BREAKING CHANGE` / `!` passa a incrementar `major` (`1.x.y → 2.0.0`).
- **Fluxo de Release PR:** ao mergear PRs na `main`, o workflow `.github/workflows/release-please.yml` abre ou atualiza automaticamente uma PR `chore(main): release X.Y.Z` (com label `autorelease: pending`). Ao aprovar e mergear essa PR, o `release-please` cria automaticamente a tag Git `vX.Y.Z` e a GitHub Release com as notas agrupadas.
- **Pré-requisito de Configuração no GitHub:** habilitar *Settings → Actions → General → Workflow permissions → Allow GitHub Actions to create and approve pull requests*.

---

## 2. PR Template Oficial e Validação no CI

O arquivo `.github/pull_request_template.md` é validado automaticamente no CI em toda PR (com **isenção explícita** para PRs automatizadas do `release-please` identificadas pela label `autorelease: pending`).

### 2.1. Estrutura Obrigatória (`.github/pull_request_template.md`)
```markdown
## Resumo
<!-- Descreva de forma objetiva o que esta PR altera e por quê. -->

## Especificações Relacionadas
<!-- Ex.: docs/specs/03-data-storage-and-async.md, docs/specs/08-implementation-roadmap.md (PR-04) -->

## Tipo de Mudança
- [ ] `feat` (nova funcionalidade)
- [ ] `fix` (correção de bug)
- [ ] `docs` (especificações ou documentação)
- [ ] `refactor` / `perf` (melhoria interna sem mudança de contrato)
- [ ] `test` / `ci` / `chore` (testes, automação ou infraestrutura)

## Como Foi Testado
<!-- Liste os comandos executados (task check, task openapi:check, task test) e cenários validados. -->

## Checklist de Qualidade e Governança
- [ ] Todo código novo/alterado está documentado em inglês (PEP 257/Google no Python; JSDoc/TSDoc no TypeScript).
- [ ] Specs vivas (`docs/specs/01`–`07`) permanecem sincronizadas com as alterações desta PR (ou N/A).
- [ ] Contrato OpenAPI sincronizado (`task openapi:check` sem drift).
- [ ] Suíte de testes determinística e gratuita ($0 — zero chamadas reais a LLMs em `tests/`).
- [ ] Nenhuma versão alterada manualmente em `pyproject.toml`, `package.json` ou `CHANGELOG.md`.
```

**Regras de Validação do Corpo da PR no CI:**
1. Presença obrigatória dos 5 cabeçalhos `##` acima.
2. Conteúdo não vazio (além dos comentários HTML) em `## Resumo`, `## Especificações Relacionadas` e `## Como Foi Testado`.
3. Pelo menos 1 opção marcada (`- [x]`) em `## Tipo de Mudança`.
4. Todos os 5 itens marcados (`- [x]`) em `## Checklist de Qualidade e Governança`.

---

## 3. Padrões Obrigatórios de Documentação de Código (`code-docs`)

Todo código de produção é documentado em **inglês** (conforme tabela de idiomas em [AGENTS.md](../../AGENTS.md#2-política-de-idioma-override-explícito-do-workspace)), diferenciando contratos de API (docstrings/docblocks) de racional de implementação (comentários inline apenas para explicar *Why*).

| Camada / Linguagem | Padrão Obrigatório | Escopo Coberto | Mecanismo de Enforcement |
| :--- | :--- | :--- | :--- |
| **Backend Python** (`backend/src/scholia/`) | **PEP 257** + **Google Python Style Guide** + **PEP 484** (tipos explícitos na assinatura **e** em `Args:`, `Returns:`, `Yields:`, `Raises:`, `Attributes:`) | 100% dos módulos, classes, `Protocol`s, funções e métodos públicos | **Automático no CI:** Ruff regras `D` (`pydocstyle`, `convention = "google"`) + `mypy --strict` |
| **Migrations Alembic** (`backend/alembic/versions/`) | Docstring de módulo (PEP 257) explicando intenção, tabelas/índices e impacto | 100% dos arquivos de migration | **Automático no CI:** Ruff `D100` habilitado sobre `alembic/versions/` |
| **Testes Python** (`backend/tests/`) | Nomes descritivos + docstrings opcionais em helpers complexos | `per-file-ignores` dispensa `D100–D104` em `tests/` | Revisão de PR (evita burocratizar cada função `test_*`) |
| **Frontend TypeScript / React** (`frontend/src/`) | **JSDoc / TSDoc** (`/** ... */`) com tipos explícitos `@param {Type}`, `@returns {Type}`, `@throws {ErrorType}` | Funções, hooks customizados, serviços, componentes de feature e interfaces/types exportados *(exceto `src/api/generated/` e `src/components/ui/`)* | Contrato `AGENTS.md` + Checklist obrigatório do PR Template + `tsc --noEmit` |

### 3.1. Configuração Canônica de Qualidade Estática
- **Ruff (`backend/pyproject.toml`):**
  - `line-length = 100`, `target-version = "py312"`
  - `select = ["E", "F", "I", "UP", "B", "SIM", "ASYNC", "D", "RUF"]`
  - `[tool.ruff.lint.pydocstyle] convention = "google"`
  - `per-file-ignores = { "tests/**" = ["D"], "alembic/versions/**" = ["D103"] }`
- **`mypy` (`backend/pyproject.toml`):**
  - `strict = true`, `plugins = ["pydantic.mypy"]`, `warn_unreachable = true`, `disallow_any_generics = true`
- **Biome (`frontend/biome.json`):**
  - Linter e formatter unificados sobre o frontend (ignorando apenas `dist/`, `coverage/` e `node_modules/`; formatando `src/api/generated/` após `openapi:sync` com linter desabilitado nesse diretório; e desabilitando apenas o formatter em `package.json` para tolerar a reserialização JSON do `release-please` sem perder o linting).
- **TypeScript (`frontend/tsconfig.json`):**
  - `"strict": true`, `"noUncheckedIndexedAccess": true`, `"noEmit": true` validado no CI.

---

## 4. Fluxo SDD no Pós-MVP (`docs/specs/changes/`)

Após a conclusão do MVP ([08-implementation-roadmap.md](08-implementation-roadmap.md)), o repositório mantém a disciplina Spec-Driven Development separando **Baseline Vivo** (`docs/specs/01`–`07`, sempre idêntico à branch `main`) de **Propostas Incrementais** (`docs/specs/changes/`):

```mermaid
flowchart LR
    IDEA["Ideia Pos-MVP (ex. FSRS ou Discursivas)"] --> PROP["Branch docs/spec-slug: entrevista e proposta"]
    PROP --> FILE["docs/specs/changes/NNN-slug.md Status: Approved"]
    FILE --> PR["PRs atomicas feat(scope): codigo + testes + delta em specs 01..07"]
    PR --> DONE["Ultima PR da feature: Status: Implemented em NNN-slug.md"]
    DONE --> REL["release-please abre Release PR minor/major"]
```

**Regras do Fluxo Pós-MVP:**
1. **Nunca poluir `01`–`07` antecipadamente:** enquanto uma feature pós-MVP está apenas planejada, toda a especificação do delta e sua quebra em PRs atômicas residem em `docs/specs/changes/NNN-<slug>.md`.
2. **Sincronização Atômica por PR:** cada PR de código (`feat(...)`) que implementa uma fatia da proposta atualiza **na mesma PR** as seções afetadas das specs vivas `01`–`07`.
3. **Bugs e Refatorações Sem Mudança de Contrato:** seguem direto via branch `fix/` ou `refactor/` sem precisar criar arquivo em `docs/specs/changes/`, atualizando `01`–`07` apenas se alguma regra/contrato for ajustada.
4. **Cabeçalho Obrigatório de Propostas (`docs/specs/changes/NNN-<slug>.md`):**
   - `Status: Proposed | Approved | Implemented | Superseded`
   - Seções: `1. Motivação e Problema`, `2. Decisões Arquiteturais`, `3. Delta sobre Specs 01–07`, `4. Plano de PRs Atômicas`, `5. Critérios de Aceite e Testes`.

---

## 5. Automação (`Taskfile.yml`) e `pre-commit`

### 5.1. Comandos Canônicos do `Taskfile.yml`

| Comando | Ação Executada |
| :--- | :--- |
| `task up` | Executa `docker compose up --build -d` e aguarda healthcheck da API. |
| `task down` | Encerra serviços mantendo volumes persistentes (`docker compose down`). |
| `task migrate` | Aplica `uv run alembic upgrade head` no banco configurado. |
| `task check:backend` | `uv run ruff check .`, `uv run ruff format --check .` e `uv run mypy src`. |
| `task check:frontend` | `pnpm --dir frontend exec biome check .` e `pnpm --dir frontend exec tsc --noEmit`. |
| `task check` | Executa `check:backend` + `check:frontend`. |
| `task format` | Aplica formatação automática (`ruff format`, `ruff check --fix`, `biome check --write`). |
| `task openapi:sync` | Roda `backend/scripts/export_openapi.py`, gera client `@hey-api/openapi-ts` e formata `src/api/generated/`. |
| `task openapi:check` | Executa `task openapi:sync` e falha se `git diff` acusar alterações não commitadas no contrato. |
| `task test:backend` | Executa Pytest (unitários + integração) com relatório de cobertura (`--cov-fail-under=80`). |
| `task test:frontend` | Executa Vitest + React Testing Library com cobertura (`>= 70%`). |
| `task test` | Executa `test:backend` + `test:frontend`. |
| `task eval` | **Manual / Offline:** instala/usa `uv run --group eval pytest evals/` consumindo APIs reais configuradas no `.env` e grava relatório local em `backend/evals/reports/`. |

### 5.2. Hooks Leves no `.pre-commit-config.yaml`
Projetados para executar em **< 3 segundos** localmente (sem rodar testes pesados nem `mypy` completo no commit):
- `pre-commit` stage: `ruff` (lint + docstrings `D`), `ruff-format`, `biome check`, validação de YAML/JSON/TOML, bloqueio de arquivos `> 5 MB` e detecção de segredos/chaves privadas.
- `commit-msg` stage: validação estrita de **Conventional Commits** no formato `<type>(<scope>): <description>`.

---

## 6. Pipeline de CI no GitHub Actions (`.github/workflows/ci.yml`)

Acionado em toda `pull_request` direcionada a `main`. Todos os jobs abaixo são obrigatórios (*required status checks*) e executam com **custo \$0 (zero chamadas reais a LLMs/embeddings)**:

| Job CI | Execução / Ferramentas | Critério de Aprovação |
| :--- | :--- | :--- |
| **`pr-governance`** | `amannn/action-semantic-pull-request` (título da PR) + validação Conventional Commits dos commits + script de verificação do `.github/pull_request_template.md` *(ignora corpo da PR quando label `autorelease: pending` estiver presente)* | Título, commits e template válidos. |
| **`backend-quality`** | `uv sync --locked --dev`, `ruff check .` (incl. regras `D`), `ruff format --check .`, `mypy src` | Zero erros de lint, docstring, formatação ou tipagem estrita. |
| **`frontend-quality`** | `pnpm install --frozen-lockfile`, `biome check .`, `tsc --noEmit` | Zero erros de lint, formatação ou TypeScript strict. |
| **`openapi-drift`** | `task openapi:check` (`export_openapi.py` + `@hey-api/openapi-ts` + `git diff --exit-code`) | Zero drift entre FastAPI e `frontend/src/api/generated/`. |
| **`backend-tests`** | Service container `postgres:17-alpine` + `alembic upgrade head` + `pytest --cov=scholia --cov-fail-under=80` (com `APP_ENV=test`, chaves de API vazias e `QdrantClient(":memory:")`) | 100% dos testes verdes e cobertura de linhas **≥ 80%**. |
| **`frontend-tests`** | `pnpm --dir frontend test:coverage` (Vitest + React Testing Library) | 100% dos testes verdes e cobertura **≥ 70%** *(excluindo `src/api/generated/**`, `src/components/ui/**`, `src/main.tsx`, `**/*.d.ts`)*. |

---

## 7. Estratégia de Testes Determinísticos e Fakes (CI \$0)

### 7.1. Pirâmide de Testes
1. **Unitários Backend (`backend/tests/unit/`):** regras de pontuação (`scoring.py`), chunker *structure-aware*, triagem determinística de páginas, `AnswerKeyParser`, `SparseBM25Encoder`, `ProgrammaticQuestionValidator` (incluindo checagem anti-fabricação de `quoted_excerpt` ≥ 60%), máquina de estados de refinamento e validação de orçamento — 100% em memória, execução em segundos.
2. **Integração Backend (`backend/tests/integration/`):** endpoints FastAPI (`httpx.AsyncClient` com `ASGITransport`), deduplicação 2 níveis + GC de blobs, trigger PostgreSQL de `question_citations`, worker `SKIP LOCKED` + `LISTEN/NOTIFY` → SSE e fluxo completo de ingestão/geração contra `postgres:17-alpine` real + `QdrantClient(":memory:")` + fakes de LLM/Embedding.
3. **Frontend (`frontend/src/**/*.test.ts(x)`):** hooks (`useJobEvents`, estado de player), formulários Zod, renderização de `<MarkdownMathRenderer />` (tabelas + LaTeX + bloqueio XSS), `<SyllabusTreeEditor />`, estados de bloqueio (`insufficient_bibliography`, `budget_exceeded`) e `<ScholiaCitationCard />` usando mocks de fetch/MSW.

### 7.2. Dublês de Teste Canônicos (`backend/tests/fakes/`)

| Componente Real | Dublê de Teste no CI | Comportamento Garantido |
| :--- | :--- | :--- |
| `LLMGateway` (`LiteLLMGateway`) | `FakeLLMGateway` | Fila programável de respostas Pydantic tipadas, contagem simulada de tokens/custo, suporte a injeção de `BudgetExceededError` e erros transitórios `429`. |
| `EmbeddingService` (`LiteLLMEmbeddingService`) | `FakeEmbeddingService` | Vetores unitários determinísticos derivados de hash do texto na dimensão configurada (preserva afinidade para textos idênticos/semelhantes em testes de busca híbrida). |
| `StorageService` (`LocalFilesystemStorage`) | `InMemoryStorageService` | Dicionário em memória validando SHA-256, CAS, proteção contra path traversal e `open_local_path` via diretório temporário controlado. |
| `VectorStore` (`QdrantVectorStore`) | `QdrantVectorStore(client=QdrantClient(":memory:"))` | Exercita **a implementação real do Qdrant** (named vectors `dense` + `sparse` `Modifier.IDF`, filtros `owner_id`/`exam_id`, e `Fusion.RRF`) sem container externo. |
| **Rede LLM Real (Bloqueio Global)** | Fixture `autouse` em `tests/conftest.py` | Monkeypatch em `litellm.acompletion`, `litellm.aembedding` e `litellm.completion` lançando `AssertionError` imediato caso qualquer teste tente escapar dos fakes. |

---

## 8. Suíte Offline de Evals de IA (`backend/evals/` — DeepEval)

Executada **exclusivamente sob demanda** pelo desenvolvedor via `task eval` (quando houver mudança em prompts, algoritmo de chunking, parâmetros RRF ou troca de modelos LLM).

- **Isolamento de Dependências:** declarada em `[dependency-groups] eval = ["deepeval>=2.0.0"]` no `backend/pyproject.toml` — **jamais** instalada na imagem Docker de runtime nem no job de CI de PRs.
- **Golden Dataset Versionado (`backend/evals/datasets/v1/`):**
  - Conteúdo sintético original (livre de copyright) cobrindo PT-BR técnico/jurídico e um tópico técnico em EN-US:
    - `syllabus.md` (2 disciplinas, 6 tópicos folha);
    - `bibliography_part1.md` e `bibliography_part2.md` (capítulos, seções, artigos numerados e fórmulas matemáticas);
    - `past_exam.md` + `answer_key.txt` (4 questões múltipla escolha + 2 certo/errado);
    - `retrieval_ground_truth.json` (consultas/tópicos mapeados aos trechos esperados).
- **Métricas e Limiares de Qualidade:**

| Métrica | Implementação | Limiar Alvo | O que Valida |
| :--- | :--- | :---: | :--- |
| **Citation Faithfulness** | DeepEval `FaithfulnessMetric` | `>= 0.90` | Escólios e justificativas por alternativa sustentados fielmente pelos chunks citados. |
| **Syllabus Alignment** | DeepEval `GEval` (rubrica versionada) | `>= 0.90` | Questão gerada aborda efetivamente o tópico solicitado da ementa. |
| **Answer Uniqueness & Quality** | DeepEval `GEval` (rubrica versionada) | `>= 0.90` | Exatamente 1 gabarito defensável, distratores plausíveis e redação no `exam.language` correto. |
| **Retrieval Recall@6** | DeepEval `ContextualRecallMetric` + Recall@6 determinístico | `>= 0.85` | Busca híbrida (`dense` + `sparse` BM25 + RRF) recupera os trechos de referência no top-6. |

- **Relatório Local:** cada execução salva `backend/evals/reports/eval_<timestamp>_<prompt_version>.json` e um resumo Markdown (diretório gitignored) contendo médias por métrica, falhas detalhadas e custo total em USD consumido na bateria.
