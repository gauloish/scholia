# Regras Operacionais do Projeto — Scholia (`AGENTS.md`)

Este arquivo é o contrato operacional permanente do repositório **Scholia** para agentes de IA e contribuidores. Ele possui precedência sobre regras globais de idioma/estilo do ambiente sempre que houver conflito explícito.

---

## 1. Metodologia: Spec-Driven Development (SDD)

1. **Fonte Única da Verdade (SSOT):** o diretório `docs/specs/` (documentos `01` a `07`) é a especificação autoritativa do sistema e deve espelhar exatamente o estado atual da branch `main`.
2. **Leitura obrigatória antes de codar:** antes de criar ou alterar qualquer arquivo de código, leia a(s) spec(s) correspondente(s) na tabela da Seção 7. Nunca invente schemas, rotas, variáveis de ambiente ou regras de negócio fora das specs.
3. **Fluxo no MVP:** siga a sequência de marcos e PRs atômicas definida em `docs/specs/08-implementation-roadmap.md`.
4. **Fluxo no Pós-MVP (Evolução Contínua):**
   - Toda nova feature pós-MVP deve nascer primeiro como proposta incremental em `docs/specs/changes/NNN-<slug>.md` (descrevendo motivação, delta sobre `01`–`07` e quebra em PRs atômicas), sem alterar antecipadamente o baseline `01`–`07` com funcionalidades ainda não implementadas.
   - Em cada PR de implementação (`feat(...)`), atualize **na mesma PR** as seções afetadas das specs vivas `01`–`07`, mantendo `main` sempre sincronizada com a documentação.
   - Ao concluir a última PR da feature, atualize o cabeçalho de `docs/specs/changes/NNN-<slug>.md` para `Status: Implemented`.
   - Correções de bugs (`fix`) e refatorações (`refactor`) sem mudança de contrato não exigem arquivo em `docs/specs/changes/`, mas devem atualizar `01`–`07` caso alguma regra de negócio ou contrato seja ajustado.

---

## 2. Política de Idioma (Override Explícito do Workspace)

Esta política sobrescreve qualquer regra global de idioma único (como `lang-en` ou `lang-pt`) para este repositório:

| Artefato | Idioma Obrigatório | Observações |
| :--- | :--- | :--- |
| Código-fonte (variáveis, funções, classes, módulos, arquivos, enums, tabelas SQL, colunas) | **Inglês** | Padrão da indústria; evitar abreviações opacas. |
| Schemas Pydantic/TypeScript, rotas REST (`/api/v1/...`), payloads JSON e nomes de env vars | **Inglês** | Contrato único Backend ↔ Frontend. |
| Mensagens de commit (Conventional Commits) | **Inglês** | Ex.: `feat(syllabus): add hierarchical topic reordering`. |
| Docstrings, comentários técnicos inline e *system prompts* de agentes | **Inglês** | Melhor precisão em LLMs e menor consumo de tokens nos prompts. |
| Especificações (`docs/specs/`), `README.md`, `AGENTS.md` e textos da interface web (UI) | **Português (PT-BR)** | Norma culta, tom técnico sóbrio e vocabulário consolidado de engenharia. |
| Conteúdo gerado por IA (questões, alternativas, escólios/justificativas) | **Dinâmico (`exam.language`)** | Padrão `pt-BR`; suporta outros idiomas (ex.: `en-US`) conforme configuração do exame. |

---

## 3. Documentação Obrigatória de Código (`code-docs`)

Todo código de produção deve ser documentado de forma rigorosa, sempre em **inglês**, distinguindo contratos de API (docstrings/docblocks) de racional de implementação (comentários inline):

1. **Python (`backend/src/scholia/`):**
   - Padrão: **PEP 257** + **Google Python Style Guide** + **PEP 484 Type Hints**.
   - Obrigatório em todos os módulos (docstring no topo do arquivo), classes, `Protocol`s, funções e métodos públicos.
   - Sempre incluir tipos explícitos tanto na assinatura PEP 484 quanto nas seções `Args:`, `Returns:`, `Yields:`, `Raises:` e `Attributes:`, descrevendo semântica de domínio (unidades, limites, nulabilidade e efeitos colaterais).
   - Validado automaticamente no CI via **Ruff regras `D` (`pydocstyle`, `convention = "google"`)** sobre `backend/src/scholia/`.
2. **TypeScript / React (`frontend/src/`):**
   - Padrão: **JSDoc / TSDoc (`/** ... */`)** com tipos explícitos em `@param {Type} name - Description`, `@returns {Type} Description` e `@throws {ErrorType} Condition`.
   - Obrigatório em funções, hooks customizados, serviços, componentes de feature e interfaces/types exportados.
   - Excetuam-se exclusivamente arquivos autogerados em `frontend/src/api/generated/` e primitivos copiados do `shadcn/ui` em `frontend/src/components/ui/`.
3. **Migrations Alembic (`backend/alembic/versions/`):**
   - Toda migration deve conter docstring de módulo descrevendo intenção, tabelas/índices afetados e eventuais impactos de retrocompatibilidade.
4. **Comentários Inline e Higiene:**
   - Use comentários inline com parcimônia apenas para explicar **por quê** (*Why*) existe uma decisão não óbvia, *trade-off* ou caso de borda — nunca narre o que a sintaxe já expressa.
   - Nunca deixe código comentado morto ou logs de histórico dentro de arquivos-fonte.
   - Tags de manutenção permitidas apenas em caixa alta com contexto: `TODO:`, `FIXME:`, `NOTE:`, `PERF:`, `SAFETY:`.

---

## 4. Governança Git, Commits e Versionamento Automático

1. **Proibição Absoluta de Push Remoto:** **NUNCA** execute `git push`, `git push --force` ou qualquer comando que envie commits a repositórios remotos. Mantenha todos os commits estritamente locais para revisão humana.
2. **GitHub Flow e Merge Commit:** nunca faça commits diretos de features ou correções na branch `main`. Crie branches curtas a partir de `main` (`feat/<escopo>`, `fix/<escopo>`, `docs/<escopo>`, `chore/<escopo>`) integradas exclusivamente via Pull Request usando **Create a merge commit** (`--no-ff`) para preservar integralmente o histórico atômico e as fronteiras de cada PR.
3. **Commits Atômicos, Granularidade e Conventional Commits:** cada commit deve representar uma mudança lógica única, coesa e compilável (sujeito ≤ 72 caracteres em inglês no imperativo, seguindo `type(scope): imperative description` com tipos `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`, `perf`, `build`).
   - **Granularidade obrigatória dentro da branch de PR:** **nunca** agrupe múltiplas camadas ou preocupações independentes (ex.: Backend + Frontend + Docker + CI + Specs) em um único commit monolítico. Separe cada unidade lógica coesa (ex.: `backend`, `frontend`, `openapi`, `docker`, `db`, `storage`, `ci`) em seu próprio commit acompanhado dos respectivos testes, garantindo que todo commit intermediário compile e passe nos testes (`git bisect`-safe).
4. **Versionamento Automático (`release-please`):** o versionamento SemVer/ZeroVer é automatizado no GitHub via `release-please`. **Nunca** altere manualmente versões em `backend/pyproject.toml`, `frontend/package.json`, `.release-please-manifest.json` ou `CHANGELOG.md` em PRs de feature/fix.
5. **PR Template:** toda PR deve preencher integralmente as seções obrigatórias de `.github/pull_request_template.md` (incluindo checkboxes de documentação e sincronização de specs).

---

## 5. Invariantes Arquiteturais Não Negociáveis

Qualquer implementação que viole um destes invariantes deve ser rejeitada:

1. **Fronteiras via `typing.Protocol`:** routers e serviços de domínio **nunca** importam ou chamam diretamente `litellm`, `qdrant_client`, `pymupdf`, `pdfplumber` ou sistema de arquivos local. Toda integração externa passa pelos 5 protocolos canônicos (`StorageService`, `DocumentParser`, `EmbeddingService`, `VectorStore`, `LLMGateway`) definidos em `docs/specs/02-system-architecture.md`.
2. **Isolamento por `owner_id`:** toda tabela de domínio raiz e todo ponto indexado no Qdrant carrega e filtra obrigatoriamente por `owner_id` (resolvido no MVP via `get_current_user_id()`).
3. **Política Estrita de Fundamentação (Escólios):** 100% das questões geradas devem possuir ao menos uma citação validada programaticamente contra `document_chunks.id` existente no PostgreSQL para o mesmo `exam_id`. Se não houver bibliografia indexada suficiente para os tópicos selecionados, a geração deve bloquear/alertar — nunca gerar questões sem lastro bibliográfico.
4. **Orçamento de Hardware Sem GPU:** é proibido introduzir modelos locais pesados (PyTorch, Docling como dependência obrigatória, OCR neural pesado, LLMs ou embeddings locais em RAM) na imagem Docker padrão. Respeitar os limites de `docs/specs/01-product-requirements.md` (≤ 2 GB RAM idle / ≤ 3,5 GB pico).
5. **Sem Serviços Extras Fora da Arquitetura:** não adicionar Redis, Celery, MinIO, LiteLLM Proxy ou stacks de tracing externas ao `docker-compose.yml` do MVP. Jobs rodam sobre PostgreSQL (`SKIP LOCKED`), SSE usa `LISTEN/NOTIFY` e `litellm` roda *in-process*.
6. **Contrato Único OpenAPI:** nunca edite manualmente arquivos em `frontend/src/api/generated/`. Toda alteração de schema/rota no FastAPI exige sincronização via `task openapi:sync`.
7. **Segredos e Logs:** chaves de API residem exclusivamente em `.env` (gitignored), validadas fail-fast por `pydantic-settings`, nunca persistidas em banco e sempre mascaradas nos logs do Loguru.

---

## 6. Testes, Custos de IA e Checklist de Validação

1. **CI 100% Determinístico e Gratuito (\$0):** a suíte em `backend/tests/` e `frontend/src/**/*.test.ts(x)` **nunca** pode realizar chamadas reais de rede ou consumir créditos de LLM/embeddings. Use exclusivamente `FakeLLMGateway`, `FakeEmbeddingService`, `InMemoryStorageService` e `QdrantClient(":memory:")` (com PostgreSQL real em testes de integração).
2. **Evals Offline Isolados:** avaliações que consomem APIs reais (DeepEval + Golden Dataset) pertencem exclusivamente a `backend/evals/` sob o dependency group isolado `uv --group eval` e só são executadas manualmente via `task eval`.
3. **Validação Obrigatória Antes de Concluir uma Tarefa:**
   - `task check` (Ruff lint/format + `D` docstrings, `mypy --strict`, Biome, `tsc --noEmit`).
   - `task openapi:check` (zero drift entre FastAPI e `frontend/src/api/generated/`).
   - `task test` (unitários + integração + cobertura mínima ≥ 80% Backend e ≥ 70% Frontend).

---

## 7. Mapa Rápido das Especificações (`docs/specs/`)

| Documento | Quando Consultar |
| :--- | :--- |
| [01-product-requirements.md](docs/specs/01-product-requirements.md) | Escopo MVP vs. pós-MVP, requisitos `RF-xx`/`RNF-xx`, regras de pontuação e política estrita de escólios. |
| [02-system-architecture.md](docs/specs/02-system-architecture.md) | Docker Compose, orçamento de RAM, árvore do monorepo, módulos, os 5 `Protocol`s e catálogo mestre de `.env`. |
| [03-data-storage-and-async.md](docs/specs/03-data-storage-and-async.md) | DDL PostgreSQL/Alembic, `StorageService` (CAS + deduplicação 2 níveis), Worker `SKIP LOCKED` e SSE `LISTEN/NOTIFY`. |
| [04-api-and-frontend-contract.md](docs/specs/04-api-and-frontend-contract.md) | Endpoints REST/SSE, erros RFC 9457, schemas Pydantic, OpenAPI-TS e mapa de telas/fluxos React. |
| [05-ingestion-and-rag.md](docs/specs/05-ingestion-and-rag.md) | Parser híbrido PyMuPDF/`pdfplumber`/VLM, 3 pipelines de chunking, embeddings e Qdrant híbrido (RRF). |
| [06-agentic-architecture-and-llm-ops.md](docs/specs/06-agentic-architecture-and-llm-ops.md) | Workflow Agno, 4 agentes e `output_schema`, loop de crítica, `LLMGateway`, custos/cache, Loguru e traces. |
| [07-engineering-governance-and-testing.md](docs/specs/07-engineering-governance-and-testing.md) | GitHub Flow, `release-please`, PR Template, CI/CD, padrões de documentação, fakes de teste e DeepEval. |
| [08-implementation-roadmap.md](docs/specs/08-implementation-roadmap.md) | Ordem de implementação do MVP por marcos (M0–M5) e PRs atômicas. |
| `docs/specs/changes/` | Propostas incrementais (`NNN-<slug>.md`) de novas features pós-MVP. |
