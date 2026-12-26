# 05 — Pipeline de Ingestão de Documentos, Chunking e RAG (Qdrant)

> **Status:** Aprovado para MVP | **Escopo:** `HybridDocumentParser` (PyMuPDF + `pdfplumber` + triagem + fallback VLM), os 3 pipelines especializados de chunking/extração, `LiteLLMEmbeddingService` + guard de dimensão, vetor esparso BM25 determinístico e modelagem da collection única `scholia_knowledge` no Qdrant com busca híbrida RRF.
> **Referências:** Contratos `DocumentParser`, `EmbeddingService` e `VectorStore` e variáveis de ambiente em [02-system-architecture.md](02-system-architecture.md); tabelas `documents`, `document_chunks`, `past_questions` e `system_embedding_config` em [03-data-storage-and-async.md](03-data-storage-and-async.md).

---

## 1. Visão Geral do Pipeline de Ingestão

Todo processamento documental executa exclusivamente no container `worker` sob o semáforo `WORKER_MAX_CONCURRENT_INGESTION_JOBS = 1` (respeitando **RNF-01**).

```mermaid
flowchart TB
    IN["Arquivo bruto no StorageService (CAS)"] --> MIME["Validacao MIME e page_range"]
    MIME --> PARSE["Fast Path: PyMuPDF multi-coluna + TOC + pdfplumber tabelas"]
    PARSE --> TRIAGE{"Triagem deterministica por pagina"}
    TRIAGE -->|OK texto limpo| MD["Pagina Markdown pronta"]
    TRIAGE -->|Escaneada ou glifos quebrados| CAP{"Dentro de MAX_VLM_PAGES_PER_DOC"}
    CAP -->|Sim e allow_vlm_fallback| VLM["Render PNG 150 DPI + VLM via LLMGateway com cache"]
    CAP -->|PDF todo escaneado excede teto| FAIL["Abortar job: vlm_limit_exceeded"]
    VLM --> MD
    MD --> ROUTE{"Roteamento por doc_type"}
    ROUTE -->|syllabus| P1["Pipeline 1: Extracao hierarquica + syllabus_topics"]
    ROUTE -->|bibliography| P2["Pipeline 2: Chunker structure-aware + document_chunks"]
    ROUTE -->|past_exam| P3["Pipeline 3: Segmentacao + gabarito + past_questions"]
    P1 --> IDX["Embeddings Denso LiteLLM + Esparso BM25"]
    P2 --> IDX
    P3 --> IDX
    IDX --> QD["Upsert na collection unica scholia_knowledge (Qdrant)"]
```

---

## 2. Parsing Híbrido Leve (`HybridDocumentParser`)

Implementa o protocolo `DocumentParser` definido em [02-system-architecture.md](02-system-architecture.md#52-documentparser-scholiamodulesingestionparsersprotocolpy) sem qualquer modelo neural local em PyTorch/ONNX.

### 2.1. Arquivos Markdown e Texto Puro (`text/markdown`, `text/plain`)
- Leitura UTF-8 com fallback controlado (`utf-8-sig`, depois `latin-1`).
- Cabeçalhos Markdown (`#`, `##`, `###`) são convertidos em entradas sintéticas de `toc` (`(level, title, page_number=1)`), preservando estrutura de capítulos/seções para escólios.

### 2.2. Fast Path para PDFs (`PyMuPDF` + `pdfplumber`)
1. **Abertura em Streaming:** usa `StorageService.open_local_path(storage_key)` e abre o PDF com `fitz.open()` iterando **uma página por vez** (liberando pixmaps e buffers imediatamente após cada página para manter pico de RAM do worker ≤ 650 MB).
2. **Extração de Sumário (TOC):** lê `doc.get_toc()` antes da iteração para mapear `page_number → (chapter, section)`.
3. **Filtro `page_range`:** se `options.page_start` / `options.page_end` forem informados, valida `1 <= page_start <= page_end <= total_pages` (caso contrário aborta com `invalid_page_range`) e processa estritamente o intervalo solicitado.
4. **Leitura Multi-Coluna:** usa ordenação espacial de colunas do `pymupdf4llm` / `fitz` (crítico em provas brasileiras em duas colunas de FGV, FCC, Cebraspe e ENEM).
5. **Reforço de Tabelas Densas (`pdfplumber`):** quando a página possui grades/linhas tabulares densas (`doc_type == "syllabus"` ou detecção de tabela complexa com células mescladas), `pdfplumber` extrai as células e converte para tabela Markdown GFM limpa.
6. **Extração Seletiva de Figuras Derivadas:** quando `options.extract_images = True`, imagens raster com dimensões `>= 150x150 px` (ignorando logotipos/marcas d'água repetidas em mais de 50% das páginas) são exportadas para `StorageService.put_derived(document_id, f"page_{page_num}_img_{idx}.png", png_bytes)`.

### 2.3. Triagem Determinística por Página e Fallback Multimodal (VLM)
Cada página extraída pelo Fast Path passa por 3 heurísticas determinísticas (custo **\$0**):

| Regra de Triagem | Condição de Reprovação | Causa Provável |
| :--- | :--- | :--- |
| **T1 — Baixa Densidade Escaneada** | `len(clean_text) < PDF_MIN_CHARS_PER_PAGE` (`80`) **E** soma da área de imagens na página `>= 35%` da área total | Página digitalizada sem camada OCR de texto. |
| **T2 — Glifos / Fórmulas Corrompidas** | Razão de caracteres `\ufffd`, marcadores `(cid:\d+)` ou Private Use Area (`U+E000..U+F8FF`) `> PDF_MAX_CORRUPTED_CHAR_RATIO` (`0.05`) | PDF com codificação de fonte quebrada ou equações matemáticas corrompidas. |
| **T3 — Colunas / Tabela Degenerada** | Mais de `20` linhas na página **E** `> 40%` das linhas têm `<= 2` caracteres úteis | Texto verticalizado ou tabela quebrada pelo extrator de fluxo. |

**Política de Acionamento do Fallback VLM:**
- Calcula-se o total de páginas reprovadas (`flagged_pages`) dentro do intervalo solicitado.
- **Proteção contra PDF 100% escaneado:** se `len(flagged_pages) > MAX_VLM_PAGES_PER_DOC` (`15`) **E** `len(flagged_pages) / len(target_pages) >= 0.70`, o job é encerrado explicitamente com `error_code = 'vlm_limit_exceeded'` e mensagem indicando a contagem de páginas escaneadas — evitando gasto inesperado de API ou ingestão silenciosamente mutilada.
- Se `allow_vlm_fallback = True` e dentro do teto `MAX_VLM_PAGES_PER_DOC`: cada página sinalizada é renderizada em PNG a `VLM_RENDER_DPI` (`150` DPI), gera `cache_key_seed = sha256(png_bytes)` e chama `LLMGateway.extract_from_image(...)` (`tier = "vision"`), substituindo o Markdown da página e registrando `used_vlm = True` e incrementando `documents.vlm_pages_used`.
- Se páginas pontuais excederem `MAX_VLM_PAGES_PER_DOC` (abaixo de 70% do documento), as excedentes permanecem com o texto do Fast Path e são registradas em `ParsedDocument.skipped_vlm_pages` como aviso visível ao usuário.

---

## 3. Os 3 Pipelines Especializados de Chunking e Extração

### 3.1. Pipeline 1 — Ementa / Edital (`ingest_syllabus`)
1. **Recorte do Conteúdo Programático:**
   - Se `page_range_start`/`page_range_end` foi informado no upload, usa exatamente essas páginas.
   - Se omitido em PDFs > 15 páginas, uma heurística determinística localiza marcadores de seção (*"CONTEÚDO PROGRAMÁTICO"*, *"OBJETOS DE AVALIAÇÃO"*, *"SYLLABUS"*, *"ANEXO"* com lista numerada) para enviar apenas a janela relevante ao extrator, reduzindo custo de tokens.
2. **Extração Hierárquica:** chama `SyllabusExtractorAgent` (definido em [06-agentic-architecture-and-llm-ops.md](06-agentic-architecture-and-llm-ops.md#21-syllabusextractoragent)) produzindo a árvore de tópicos (`depth <= 6`).
3. **Persistência e Vetorização:**
   - Insere nós em `syllabus_topics` (`source_document_id = document.id`).
   - Gera texto canônico por nó contendo o caminho hierárquico completo (ex.: `"Direito Administrativo > Atos Administrativos > 2.3 Atributos: Presunção de legitimidade, imperatividade e autoexecutoriedade"`).
   - Vetoriza (`dense` + `sparse` BM25) e grava no Qdrant com `point_id = topic.id`, `doc_type = "syllabus"`.
   - Sempre que o usuário edita, move ou cria um nó manualmente via API (`RF-03`), o serviço re-vetoriza apenas o nó afetado (e seus filhos se o caminho pai mudou) de forma síncrona/leve.

### 3.2. Pipeline 2 — Bibliografia (`ingest_bibliography` — Escólios Verificáveis)
Projetado especificamente para preservar rastreabilidade exata de obra, capítulo, seção e página (**RNF-02**).

1. **Máquina de Estado Estrutural (Chapter/Section Tracking):**
   - Cruza `ParsedDocument.toc` com headings Markdown (`#`, `##`, `###`) para atribuir a cada parágrafo/bloco `(work_title, author, chapter, section, page_number)`.
   - Se `work_title` não foi preenchido no upload, utiliza `original_filename` sem extensão como fallback.
2. **Algoritmo *Structure-Aware Recursive Splitting*:**
   - **Tamanho alvo:** `400` a `600` tokens (contados deterministicamente via `tiktoken` `cl100k_base`).
   - **Limites rígidos:** mínimo `80` tokens (blocos menores são fundidos ao bloco adjacente dentro da mesma seção); máximo `700` tokens.
   - **Overlap:** `60` a `80` tokens preservando fronteiras de sentença/parágrafo — **nunca cruza fronteiras de capítulo (`chapter`)**.
   - **Preservação de Blocos Atômicos:** tabelas Markdown e blocos de equação LaTeX (`$$...$$`) são mantidos íntegros dentro de um único chunk sempre que `<= 700` tokens.
   - Metadados de página: cada chunk registra o menor `page_start` e o maior `page_end` dos blocos originais que o compõem.
3. **Dual Storage + Vínculo a Tópicos (`chunk_topics`):**
   - Persiste todos os chunks em `document_chunks` (gerando `UUID` fixo) dentro de uma transação controlada.
   - Gera vetores `dense` (em lotes `EMBEDDING_BATCH_SIZE = 64`) e `sparse` BM25.
   - **Vinculação a Tópicos da Ementa:**
     - Se `documents.default_topic_ids` não for vazio → insere em `chunk_topics` com `source = 'manual'`.
     - Caso contrário, se o exame já possuir tópicos vetorizados (`doc_type = "syllabus"`), executa busca híbrida top-3 por chunk e vincula automaticamente os tópicos com similaridade densa cosseno `>= 0.58` (`source = 'auto'`, salvando `similarity_score`). Chunks abaixo do limiar permanecem ativos com `topic_ids = []` (disponíveis para associação manual posterior).
   - Realiza `VectorStore.upsert_points(...)` com `point_id = chunk.id`, `doc_type = "bibliography"`.

### 3.3. Pipeline 3 — Provas Antigas (`ingest_past_exam` — 1 Ponto = 1 Questão Completa)
1. **Extração de Gabarito (`AnswerKeyParser`):**
   - Prioridade de leitura: (1) `answer_key_file_id` (PDF/CSV/TXT parseado), (2) `answer_key_raw_text`, (3) detecção automática de bloco/tabela de gabarito nas últimas páginas do caderno de prova.
   - Normalização canônica: `"A"`–`"E"` (maiúsculas), `"C" / "CERTO" / "V"` → `"TRUE"`, `"E" / "ERRADO" / "F"` → `"FALSE"`, `"X" / "ANULADA" / "*"` → `None`.
2. **Segmentação Determinística de Questões:**
   - Divide o Markdown contínuo das páginas usando padrões de cabeçalho de questão (`QUESTÃO\s+\d+`, `Questão\s+\d+`, `ITEM\s+\d+`, numeração sequencial `^\d+[\.\)]\s+` coerente com a sequência do caderno).
   - **Propagação de Texto-Base Compartilhado:** cabeçalhos no formato *"Texto para as questões X a Y"* ou *"Considere o trecho a seguir para responder às questões X e Y"* são detectados e prefixados ao contexto de cada questão do intervalo antes da normalização.
3. **Normalização Estruturada em Lotes:**
   - Envia lotes de **5 a 10 questões segmentadas** + fatia correspondente do gabarito ao `PastQuestionExtractorAgent` ([06-agentic-architecture-and-llm-ops.md](06-agentic-architecture-and-llm-ops.md#22-pastquestionextractoragent)).
   - Associa `has_visual_dependency = True` se o agente identificar referência a figura/gráfico/imagem ou se houver imagem derivada na região da questão, anexando `derived_image_keys` da página.
4. **Indexação Atômica (Invariante 1:1):**
   - Persiste cada questão em `past_questions` e auto-classifica `past_question_topics` (mesmo limiar `>= 0.58` contra `doc_type = "syllabus"`, ou `default_topic_ids` manuais).
   - **Invariante Estrito:** gera exatamente **1 ponto vetorial no Qdrant por questão completa** (`point_id = past_question.id`, `doc_type = "past_exam"`), vetorizando `stem + "\n" + opções formatadas` (jamais fatiar enunciado separado de alternativas).

---

## 4. Embeddings (`LiteLLMEmbeddingService`) e Vetor Esparso BM25

### 4.1. Embeddings Densos via LiteLLM + Guard de Compatibilidade (`RNF-08`)
- Implementa `EmbeddingService` invocando `litellm.aembedding(model=EMBEDDING_MODEL, input=batch, dimensions=EMBEDDING_DIMENSIONS)` em lotes de `EMBEDDING_BATCH_SIZE` (`64`).
- Antes de cada lote, verifica orçamento via `LLMGateway.check_budget(...)` e registra tokens e custo estimado em `llm_usage_logs` (`agent_role = "embedding"`).
- **Guard no Startup (`system_embedding_config`):**
  1. Ao iniciar `backend` ou `worker`, consulta `system_embedding_config (id = 1)`.
  2. Se ausente: persiste `(EMBEDDING_MODEL, EMBEDDING_DIMENSIONS, QDRANT_COLLECTION_NAME)` e chama `VectorStore.ensure_collection(EMBEDDING_DIMENSIONS)`.
  3. Se presente e divergente do `.env`: registra erro crítico no Loguru, expõe `embedding_config_mismatch` em `GET /api/v1/health`, bloqueia novos jobs de ingestão/simulado com `503 embedding_config_mismatch`, e aguarda confirmação explícita do usuário via `POST /api/v1/system/reindex-embeddings`.
  4. **Fluxo de Reindexação (`reindex_embeddings`):** recria a collection no Qdrant com a nova dimensionalidade, atualiza `system_embedding_config` e re-vetoriza todos os registros existentes em `syllabus_topics`, `document_chunks` e `past_questions` diretamente do PostgreSQL (sem re-parsear PDFs nem re-executar VLM).

### 4.2. Vetor Esparso Lexical BM25 Determinístico (Zero GPU / Zero Modelo Neural)
Para garantir recuperação exata de artigos de lei (*"Art. 37, § 6º"*), súmulas, siglas (*"LC 101/2000"*, *"IAM"*, *"RFC 9457"*) e fórmulas:

1. **Pré-processamento (`SparseBM25Encoder`):**
   - Normalização Unicode NFKC + remoção de acentos para matching tolerante, preservando números, códigos legais e identificadores compostos (ex.: `art. 37` → token `art_37`, `§ 6º` → `par_6`).
   - Remoção de lista compacta estática de stopwords em PT-BR e EN.
2. **Hashing Determinístico + Ponderação TF + IDF Nativo do Qdrant:**
   - Cada termo é mapeado para um índice inteiro estável `int.from_bytes(blake2b(term.encode(), digest_size=4).digest(), "big") % 2_000_000`.
   - O valor do termo no vetor esparso usa saturação TF (`(tf * (k1 + 1)) / (tf + k1 * (1 - b + b * (doc_len / avg_len)))`, com `k1 = 1.2`, `b = 0.75`, `avg_len = 250`).
   - A collection no Qdrant configura `SparseVectorParams(modifier=Modifier.IDF)`, delegando ao Qdrant o cálculo dinâmico exato do IDF sobre o corpus indexado — **0 MB de vocabulário em RAM** no worker e 100% compatível com `QdrantClient(":memory:")` nos testes do CI.

---

## 5. Modelagem da Collection Única no Qdrant (`scholia_knowledge`)

### 5.1. Configuração da Collection e Índices de Payload
- **Collection única:** nome configurado por `QDRANT_COLLECTION_NAME` (padrão `scholia_knowledge`).
- **Named Vectors:**
  - `dense`: `VectorParams(size=EMBEDDING_DIMENSIONS, distance=Distance.COSINE, on_disk=False)`
  - `sparse`: `SparseVectorParams(modifier=Modifier.IDF)`
- **HNSW Particionado por Tenant (`exam_id`):** `HnswConfigDiff(m=0, payload_m=16)` combinado com índice de payload `is_tenant=True` em `exam_id` (recomendação oficial do Qdrant para isolamento rápido por exame sem multiplicar collections nem desperdiçar RAM).
- **`on_disk_payload = True`:** mantém metadados extensos fora da RAM principal do Qdrant (protegendo o orçamento de `768m` definido em `02`).

| Campo do Payload | Tipo Qdrant | Índice | Obrigatório em | Uso |
| :--- | :--- | :---: | :--- | :--- |
| `owner_id` | `KEYWORD` | Sim | Todos | Isolamento multi-tenant (`RNF-11`). |
| `exam_id` | `KEYWORD` | Sim (`is_tenant=True`) | Todos | Isolamento físico de grafo HNSW por exame. |
| `doc_type` | `KEYWORD` | Sim | Todos | Filtra `syllabus`, `bibliography` ou `past_exam`. |
| `document_id` | `KEYWORD` | Sim | `bibliography`, `past_exam`, `syllabus` (se extraído) | Exclusão e reprocessamento por documento. |
| `topic_ids` | `KEYWORD` (lista) | Sim | `bibliography`, `past_exam` | Filtra chunks/provas vinculados aos tópicos do simulado. |
| `is_active` | `BOOL` | Sim | Todos | Respeita curadoria (`RF-07`) e desativação de chunks. |
| `has_visual_dependency` | `BOOL` | Sim | `past_exam` | Exclui questões dependentes de imagem ausente do *few-shot*. |
| `work_title` | `KEYWORD` | Não | `bibliography` | Apoio de exibição e diagnóstico em traces. |
| `page_start` | `INTEGER` | Não | `bibliography`, `past_exam` | Localização da citação e diversificação de página. |

### 5.2. Algoritmo de Busca Híbrida (RRF) e Políticas de Recuperação

A busca híbrida executa uma única chamada `client.query_points(...)` com `Prefetch` duplo fundido via **Reciprocal Rank Fusion (RRF)**:

$$\text{Score}_{\text{RRF}}(d) = \sum_{r \in \{\text{dense},\, \text{sparse}\}} \frac{1}{k + \text{rank}_r(d)} \quad (k = 60)$$

- **Filtro base obrigatório em TODA consulta:** `owner_id == query.owner_id` AND `exam_id == query.exam_id` AND `doc_type == query.doc_type` AND (quando `only_active=True`) `is_active == True`.
- **Recuperação Bibliográfica para Geração de Questão (`bibliography`):**
  - `Prefetch(using="dense", limit=24)` + `Prefetch(using="sparse", limit=24)` → `Fusion.RRF` → retorna top `12` candidatos, aplicando em seguida **filtro de diversidade** no `Retriever` (no máximo `3` chunks do mesmo par `(document_id, page_start)`) para selecionar **`6` chunks finais** injetados no `QuestionGeneratorAgent`.
  - Se `topic_ids` específicos retornarem menos de `2` chunks vinculados diretamente, o retriever expande a consulta para os **nós descendentes** da subárvore daquele tópico em `syllabus_topics` antes de concluir que há lacuna.
- **Recuperação de *Few-Shot* de Provas Antigas (`past_exam`):**
  - Filtro adicional obrigatório: `is_active == True` AND `has_visual_dependency == False` AND `correct_answer IS NOT NULL`.
  - Busca top `3` questões semelhantes ao tópico solicitado. Se não houver questões vinculadas ao tópico específico, realiza fallback para top `3` questões ativas de qualquer tópico do mesmo `exam_id` (para manter o estilo da banca). Se o exame não possuir provas antigas, o gerador opera normalmente sem *few-shot*, mantendo exigência total de bibliografia.
