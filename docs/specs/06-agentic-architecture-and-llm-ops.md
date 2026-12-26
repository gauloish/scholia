# 06 — Camada Agêntica (Agno), LiteLLM, Custos e Observabilidade

> **Status:** Aprovado para MVP | **Escopo:** Workflow Determinístico de Geração e Crítica, Especificação dos 4 Agentes Agno e seus `output_schema` Pydantic, Validação Programática Anti-Alucinação, `LiteLLMGateway` (3 Tiers, Cache, Hard Caps e Ledger), Loguru Estruturado e Rastreamento Local (`agent_execution_traces`).
> **Referências:** Contratos `LLMGateway` e catálogo `.env` em [02-system-architecture.md](02-system-architecture.md); tabelas `llm_usage_logs`, `llm_response_cache` e `agent_execution_traces` em [03-data-storage-and-async.md](03-data-storage-and-async.md); recuperação híbrida em [05-ingestion-and-rag.md](05-ingestion-and-rag.md).

---

## 1. Arquitetura de Orquestração (Workflow Determinístico + Agno)

A geração de simulados e as extrações estruturadas **não** usam equipes autônomas conversando livremente. O backend orquestra um **workflow determinístico em Python** (`backend/src/scholia/ai/workflows/`) que aciona **4 agentes Agno especializados** (`agno.agent.Agent`) configurados com `output_schema` (Pydantic v2) e conectados exclusivamente através do adaptador `LLMGateway`.

```mermaid
sequenceDiagram
    participant WK as Worker Job
    participant WF as SimulationWorkflow
    participant QD as Retriever Qdrant
    participant GEN as QuestionGeneratorAgent
    participant VAL as ProgrammaticValidator
    participant CRT as QuestionCriticAgent
    participant DB as PostgreSQL

    WK->>WF: Iniciar geracao (simulation_id, topic_ids, N)
    loop Para cada slot de questao 1..N
        WF->>DB: check_budget (daily e job caps)
        WF->>QD: Recuperar 6 chunks bibliografia + 3 few-shot
        loop Rodada r = 0..MAX_REFINEMENT_ROUNDS
            WF->>GEN: Gerar questao com chunks, few-shot e feedback anterior
            GEN-->>WF: GeneratedQuestionDraft + Usage
            WF->>DB: Gravar trace (step generator) e usage_log
            WF->>VAL: Validar chunk_ids no DB, excerpt >= 60%, formato e duplicidade
            alt Falha programatica (0 tokens)
                VAL-->>WF: Erros determinísticos para refinamento
            else Passou validacao programatica
                WF->>CRT: Auditar aderencia, unicidade gabarito e fidelidade escolio
                CRT-->>WF: CriticVerdict + Usage
                WF->>DB: Gravar trace (step critic) e usage_log
                alt CriticVerdict.approved == True
                    WF->>DB: Persistir simulation_question e question_citations
                    WF->>WK: Atualizar progresso SSE (questao concluida)
                else Reprovado pelo Critico
                    CRT-->>WF: CriticIssue[] para proxima rodada
                end
            end
        end
    end
    WF->>DB: Marcar simulation status = ready
```

---

## 2. Especificação dos 4 Agentes Agno e *Structured Outputs*

Todos os *system prompts* residem versionados em `backend/src/scholia/ai/prompts/v1/` em **inglês** (conforme `AGENTS.md`). Cada prompt carrega identificador explícito `prompt_version` (ex.: `syllabus_extractor:v1`, `question_generator:v1`) propagado em `UsageContext`, `llm_response_cache` e `agent_execution_traces`.

### 2.1. `SyllabusExtractorAgent`
- **Arquivo:** `scholia/ai/agents/syllabus_extractor.py` | **Prompt:** `prompts/v1/syllabus_extractor.md`
- **Tier / Parâmetros:** `tier = "fast"`, `temperature = 0.0`, `max_tokens = 4096`, cache **habilitado** (`cache_key_seed = sha256(normalized_pages)`).
- **Responsabilidade:** transformar o texto da seção de conteúdo programático de um edital em uma árvore limpa de disciplinas, tópicos e subtópicos preservando os códigos originais e o idioma do edital.
- **`output_schema`:**
  ```python
  class SyllabusNodeDraft(BaseModel):
      """Single hierarchical syllabus node emitted by SyllabusExtractorAgent."""

      code: str | None = Field(default=None, max_length=40)
      title: str = Field(min_length=2, max_length=300)
      description: str | None = None
      children: list["SyllabusNodeDraft"] = Field(default_factory=list)


  class SyllabusTreeOutput(BaseModel):
      """Root structured output containing top-level syllabus disciplines and nested topics."""

      topics: list[SyllabusNodeDraft] = Field(min_length=1)
  ```

### 2.2. `PastQuestionExtractorAgent`
- **Arquivo:** `scholia/ai/agents/past_question_extractor.py` | **Prompt:** `prompts/v1/past_question_extractor.md`
- **Tier / Parâmetros:** `tier = "fast"`, `temperature = 0.0`, `max_tokens = 4096`, cache **habilitado** (`cache_key_seed = sha256(batch_text + answer_key_slice)`).
- **Responsabilidade:** normalizar lotes de `5` a `10` questões segmentadas de provas antigas em Markdown/LaTeX limpo, pareando o gabarito oficial e detectando dependência visual (`has_visual_dependency`).
- **`output_schema`:**
  ```python
  class ExtractedOptionDraft(BaseModel):
      """Single multiple-choice option extracted from a past exam."""

      label: str = Field(pattern=r"^[A-E]$")
      text: str = Field(min_length=1)


  class ExtractedPastQuestionDraft(BaseModel):
      """Normalized past exam question ready for relational storage and atomic indexing."""

      question_number: str | None = None
      question_type: Literal["multiple_choice", "true_false"]
      stem: str = Field(min_length=10)
      options: list[ExtractedOptionDraft] = Field(default_factory=list)
      correct_answer: str | None = None
      has_visual_dependency: bool = False
      page_number: int | None = None


  class ExtractedQuestionBatchOutput(BaseModel):
      """Batch output emitted by PastQuestionExtractorAgent."""

      questions: list[ExtractedPastQuestionDraft]
  ```

### 2.3. `QuestionGeneratorAgent`
- **Arquivo:** `scholia/ai/agents/generator.py` | **Prompt:** `prompts/v1/question_generator.md`
- **Tier / Parâmetros:** `tier = "strong"`, `temperature = 0.4`, `max_tokens = 2500`, cache **desabilitado** (`cache_key_seed = None` para garantir questões inéditas a cada simulado).
- **Inputs Injetados pelo Workflow:**
  1. `target_language` (`exam.language`, padrão `pt-BR`) e `board` (banca alvo).
  2. `question_format`, `options_count`, `difficulty` (`easy`, `medium` ou `hard`).
  3. Caminho completo do tópico da ementa (`Disciplina > Tópico > Subtópico`).
  4. Lista de `6` chunks bibliográficos rotulados com cabeçalho rígido: `[CHUNK_ID: <uuid> | Work: <title> | Chapter: <chapter> | Pages: <start>-<end>]`.
  5. Até `3` questões *few-shot* ativas de provas antigas (quando `use_past_exam_style = True`).
  6. Resumo curto dos enunciados já aprovados neste simulado (anti-duplicidade).
  7. Lista de erros da barreira programática ou `CriticIssue[]` da rodada anterior (quando `round > 0`).
- **Política de Tools:** RAG é injetado deterministicamente pelo workflow (sem tool calls livres no MVP), garantindo custo previsível e rastreabilidade total.
- **`output_schema`:**
  ```python
  class GeneratedOptionDraft(BaseModel):
      """Option with mandatory scholium explanation for multiple-choice or true/false items."""

      label: str = Field(pattern=r"^([A-E]|TRUE|FALSE)$")
      text: str = Field(min_length=1)
      explanation: str = Field(min_length=15)


  class CitationDraft(BaseModel):
      """Verifiable bibliographic reference bound to a retrieved document chunk."""

      chunk_id: UUID
      option_label: str = Field(pattern=r"^([A-E]|TRUE|FALSE|GENERAL)$")
      quoted_excerpt: str = Field(min_length=15, max_length=600)


  class GeneratedQuestionDraft(BaseModel):
      """Complete newly generated exam question with verifiable bibliographic scholia."""

      question_type: Literal["multiple_choice", "true_false"]
      difficulty: Literal["easy", "medium", "hard"]
      stem: str = Field(min_length=20)
      options: list[GeneratedOptionDraft] = Field(min_length=2, max_length=5)
      correct_answer: str = Field(pattern=r"^([A-E]|TRUE|FALSE)$")
      general_scholium: str = Field(min_length=30)
      citations: list[CitationDraft] = Field(min_length=1)
  ```
  - *Nota de modelagem para `true_false`:* `options` contém exatamente 2 entradas de comentário (`label = "TRUE"` e `label = "FALSE"`) explicando por que a assertiva é verdadeira ou falsa (no player, a UI exibe os botões Certo/Errado; na revisão, exibe ambos os comentários fundamentados).

### 2.4. `QuestionCriticAgent`
- **Arquivo:** `scholia/ai/agents/critic.py` | **Prompt:** `prompts/v1/question_critic.md`
- **Tier / Parâmetros:** `tier = "critic"` (herda `LLM_MODEL_STRONG` se `LLM_MODEL_CRITIC` estiver vazio — configurar um provedor distinto em `LLM_MODEL_CRITIC` reduz viés de confirmação), `temperature = 0.0`, `max_tokens = 1500`, cache **desabilitado**.
- **Responsabilidade:** auditar rigorosamente o `GeneratedQuestionDraft` contra os chunks bibliográficos originais e o tópico da ementa em 4 dimensões independentes.
- **`output_schema`:**
  ```python
  class CriticIssue(BaseModel):
      """Specific actionable defect identified by QuestionCriticAgent."""

      severity: Literal["blocking", "minor"]
      field: Literal["stem", "options", "correct_answer", "citations", "scholium", "syllabus"]
      reason: str = Field(min_length=10)
      fix_instruction: str = Field(min_length=10)


  class CriticVerdict(BaseModel):
      """Structured quality audit verdict governing acceptance or refinement."""

      syllabus_alignment_ok: bool
      single_unambiguous_answer_ok: bool
      scholia_faithfulness_ok: bool
      language_and_style_ok: bool
      approved: bool
      issues: list[CriticIssue] = Field(default_factory=list)
  ```
- **Regra de Aprovação (enforced em código, não confiando apenas na flag booleana do LLM):** a questão só é considerada aprovada se `approved is True` **E** todas as 4 flags booleanas forem `True` **E** não existir nenhum `issue` com `severity == "blocking"`.

---

## 3. Barreira Programática (0 Tokens) e Loop de Autocorreção

### 3.1. `ProgrammaticQuestionValidator` (Executado Antes e Depois do Crítico)
Valida deterministicamente a saída do `QuestionGeneratorAgent` sem consumir tokens de LLM:

1. **Integridade de `chunk_id` (`RNF-02`):** todos os `citation.chunk_id` devem existir no conjunto de chunks recuperados naquela etapa **E** existir ativos em `document_chunks` pertencentes ao `exam_id`.
2. **Verificação Anti-Fabricação de Trecho (`quoted_excerpt`):** para cada citação, normaliza acentos/espaços/pontuação e exige sobreposição lexical de **≥ 60%** dos tokens do `quoted_excerpt` dentro do `document_chunks.content` correspondente (impede que o modelo associe uma frase inventada a um `chunk_id` real).
3. **Integridade de Formato e Gabarito:**
   - Em `multiple_choice`: `len(options) == simulation.options_count`, labels exatos `["A".."D"]` ou `["A".."E"]` sem repetição, e `correct_answer` presente nos labels.
   - Em `true_false`: `correct_answer in {"TRUE", "FALSE"}`.
4. **Proibição de Referência Visual Órfã:** rejeita enunciados contendo padrões como *"observe a figura abaixo"*, *"no gráfico a seguir"*, *"conforme a imagem"* (já que o MVP não gera imagens).
5. **Anti-Duplicidade Intra-Simulado:** calcula similaridade Jaccard de 3-gramas de palavras entre o novo `stem` e os enunciados já aprovados no simulado; rejeita se `>= 0.75`.

Se a barreira programática reprovar a questão, os defeitos retornam imediatamente ao `QuestionGeneratorAgent` sem gastar chamada no `QuestionCriticAgent`.

### 3.2. Limites do Loop de Refinamento e Resiliência do Job
- **Rodadas por conjunto de chunks:** no máximo `MAX_REFINEMENT_ROUNDS` (`2`) refinamentos (`3` gerações no total).
- **Fallback de Re-Retrieval:** se após `MAX_REFINEMENT_ROUNDS` a questão ainda não for aprovada, o workflow executa **1 tentativa adicional** consultando o Qdrant com `exclude_point_ids` dos chunks anteriores (buscando ângulo/seção distinta do mesmo tópico).
- **Teto Global de Segurança do Job:** o workflow limita o total de invocações ao gerador a `requested_question_count * 4` e checa `cancel_requested` e `check_budget()` antes de cada chamada. Se não for possível gerar todas as questões solicitadas respeitando a Política Estrita de Fundamentação, o job falha explicitamente (`error_code = 'generation_quality_threshold_failed'` ou `'budget_exceeded'`), sem persistir simulado incompleto ou sem lastro.
- **Distribuição de Tópicos e Dificuldades:**
  - Os `requested_question_count` slots são distribuídos de forma balanceada (*round-robin*) entre os `selected_topic_ids` elegíveis.
  - Quando `difficulty == "mixed"`, o workflow distribui os slots na proporção padrão `25% easy`, `50% medium`, `25% hard`.

---

## 4. `LiteLLMGateway` — Roteamento, Cache, Custos e Retries

Implementa `LLMGateway` ([02-system-architecture.md](02-system-architecture.md#55-llmgateway-scholiaaillmprotocolpy)) usando a biblioteca Python `litellm` **in-process** (sem container de proxy separado).

### 4.1. Matriz de Roteamento por Tiers

| Tier Lógico | Variável de Ambiente | Fallback | Agentes / Usos | Cache Habilitado |
| :--- | :--- | :--- | :--- | :---: |
| `fast` | `LLM_MODEL_FAST` | *(obrigatória)* | `SyllabusExtractorAgent`, `PastQuestionExtractorAgent` | Sim |
| `strong` | `LLM_MODEL_STRONG` | *(obrigatória)* | `QuestionGeneratorAgent` | Não |
| `critic` | `LLM_MODEL_CRITIC` | Herda `LLM_MODEL_STRONG` | `QuestionCriticAgent` | Não |
| `vision` | `LLM_MODEL_VISION` | Herda `LLM_MODEL_FAST` | `extract_from_image` (fallback VLM de páginas) | Sim |

### 4.2. Resiliência, Structured Output e Cache Determinístico
1. **Validação de Startup (Fail-Fast):** `config.py` inspeciona os prefixos de provedor (`openai/`, `gemini/`, `anthropic/`) dos modelos configurados (`LLM_MODEL_*` e `EMBEDDING_MODEL`) e valida que a respectiva chave (`OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`) está preenchida quando `APP_ENV != "test"`.
2. **Structured Outputs + Reparo:** passa `response_format=response_model` ao `litellm.acompletion`; caso um provedor/modelo retorne JSON malformado, executa no máximo `1` tentativa de reparo com o erro de validação Pydantic antes de propagar falha.
3. **Retries e Timeout:** aplica `timeout=LLM_REQUEST_TIMEOUT_SECONDS` (`90s`) e até `LLM_MAX_RETRIES` (`3`) com backoff exponencial (`2s, 4s, 8s` + jitter) exclusivamente para erros transitórios (`RateLimitError`, `APIConnectionError`, `ServiceUnavailableError`, `Timeout`).
4. **Cache (`llm_response_cache`):** quando `LLM_CACHE_ENABLED = True` e `request.cache_key_seed` está preenchido, calcula `cache_key = sha256(f"{resolved_model}:{context.prompt_version}:{request.cache_key_seed}")`. Em cache hit, retorna imediatamente validando no `response_model`, gravando registro em `llm_usage_logs` com `estimated_cost_usd = 0.000000` e `cached = True` (assim retries de ingestões grandes custam \$0 nas páginas já extraídas).

### 4.3. Guardrails de Custo (Hard Caps) e Ledger Local
- **Verificação Pré-Chamada (`check_budget`):** antes de disparar qualquer chamada não cacheada, soma em `llm_usage_logs`:
  1. Gasto diário UTC do `owner_id` vs. `MAX_DAILY_COST_USD` (padrão `5.00`).
  2. Gasto acumulado do `job_id` atual vs. `MAX_COST_USD_PER_JOB` (padrão `1.00`).
  - Se qualquer teto for atingido ou excedido, lança `BudgetExceededError` (API responde `429 budget_exceeded`; Worker falha o job sem retry com `error_code = 'budget_exceeded'`).
- **Cálculo e Registro (`llm_usage_logs`):** após cada chamada bem-sucedida, estima o custo via `litellm.completion_cost(completion_response=resp)` (caso o modelo não conste na tabela interna do LiteLLM, grava `0.000000` e emite warning no Loguru) e persiste tokens, latência, modelo, `tier`, `agent_role`, `exam_id` e `job_id`.

---

## 5. Observabilidade Local (Loguru e `agent_execution_traces`)

### 5.1. Logging Estruturado (Loguru)
- **Interceptação Unificada:** `scholia/core/logging.py` instala `InterceptHandler` redirecionando todo o módulo padrão `logging` (`uvicorn`, `fastapi`, `sqlalchemy`, `litellm`, `agno`) para o Loguru.
- **Formato e Nível:** controlados por `LOG_LEVEL` (`INFO`) e `LOG_FORMAT` (`pretty` colorido para terminal local ou `json` serializado para inspeção estruturada).
- **Correlação Automática (`contextvars`):** middleware HTTP da API injeta `request_id` (header `X-Request-ID` ou UUID gerado) e o Worker injeta `job_id`, `exam_id`, `owner_id` e `agent_role` em cada linha de log.
- **Redaction Obrigatório (`RNF-07`):** filtro dedicado no sink do Loguru aplica regex de mascaramento (`***REDACTED***`) antes de emitir qualquer linha sobre padrões de chaves (`sk-[A-Za-z0-9_-]+`, `AIza[A-Za-z0-9_-]+`, `sk-ant-[A-Za-z0-9_-]+`), tokens `Bearer ...` e credenciais em URLs (`://user:pass@`).

### 5.2. Persistência e Retenção de `agent_execution_traces`
- A cada invocação dos 4 agentes, o workflow persiste um registro em `agent_execution_traces` com:
  - `trace_id` (1 UUID por questão ou lote), `step_index` sequencial, `agent_role`, `prompt_version`, `model`;
  - `retrieved_chunks_json` (`[{"chunk_id": "...", "rrf_score": 0.031, "work_title": "...", "page_start": 42}]`);
  - `few_shot_question_ids`, `tool_calls_json`, `structured_output_json`, `critic_verdict_json`, `latency_ms`, `status`;
  - `raw_prompt_messages`: gravado apenas se `TRACE_STORE_FULL_PROMPTS = True`.
- **Rotina de Retenção (Higiene de Disco):** a cada inicialização do worker e a cada 24h em execução contínua, executa limpeza leve definindo `raw_prompt_messages = NULL` nos registros mais antigos que `TRACE_RETENTION_DAYS` (`30` dias), preservando os metadados estatísticos e de auditoria de escólios sem inflar o volume `pg_data`.
- **Prontidão para OpenTelemetry (Pós-MVP):** o formato `(trace_id, step_index, agent_role, latency_ms, model)` permite acoplar futuramente um exportador OTLP/OpenInference para Arize Phoenix ou Langfuse apenas no `LLMGateway`/workflow sem alterar contratos dos agentes.
