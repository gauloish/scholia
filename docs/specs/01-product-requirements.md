# 01 — Especificação de Produto e Requisitos (PRD)

> **Status:** Aprovado para MVP | **Escopo:** Visão de Domínio, Recorte MVP vs. Pós-MVP, Requisitos Funcionais (RF), Requisitos Não Funcionais (RNF) e Regras de Negócio.

---

## 1. Visão do Produto e Domínio

O **Scholia** (em referência a *scholia* / escólio — anotações e comentários críticos de estudo à margem de textos clássicos) é uma aplicação web agêntica projetada para preparação de alto rigor em provas, vestibulares, concursos públicos e certificações técnicas.

O produto unifica quatro pilares interdependentes em um ciclo fechado de estudo verificável:

1. **Ementa / Edital (`Syllabus`):** estrutura hierárquica oficial de disciplinas, tópicos e subtópicos cobrados na avaliação.
2. **Bibliografia (`Bibliography`):** acervo de fontes primárias (livros, apostilas, legislação, artigos e documentação técnica) que fundamenta factualmente os tópicos da ementa.
3. **Provas Antigas (`Past Exams`):** cadernos anteriores da banca/instituição (enunciados, alternativas, gabaritos, ano e banca) usados como referência estilística (*few-shot*) e calibragem de complexidade.
4. **Simulação com Escólios (`Simulations & Scholia`):** geração, aplicação e correção de simulados alinhados à ementa e ao estilo das provas antigas, onde **toda questão e cada alternativa comentada são estritamente lastreadas em trechos reais e rastreáveis da bibliografia**.

### 1.1. Contexto de Uso e Evolução
- **Persona Inicial (MVP):** estudante/candidato operando a aplicação **100% localmente** em máquina pessoal via Docker Compose, sem GPU dedicada e com RAM compartilhada com sistema operacional e IDE.
- **Premissa de Evolução Futura:** embora o MVP não exponha autenticação ou hospedagem pública, o domínio e a persistência são desenhados desde o início com isolamento por proprietário (`owner_id`), configuração estrita via variáveis de ambiente e abstrações de fronteira que preservam o caminho para futura operação web multiusuário.

### 1.2. Jornada Ponta a Ponta do Usuário (MVP)

```mermaid
flowchart LR
    A["1. Criar Exame (banca, idioma, regras)"] --> B["2. Importar e Ajustar Ementa (árvore editável)"]
    B --> C["3. Ingerir Bibliografia e Provas Antigas"]
    C --> D["4. Configurar e Gerar Simulado (assíncrono)"]
    D --> E["5. Responder Simulado (Markdown e LaTeX)"]
    E --> F["6. Correção com Escólios Verificáveis"]
    F --> G["7. Analisar Métricas por Tópico e Custos LLM"]
    G -.->|Focar tópicos com menor acerto| D
```

---

## 2. Recorte de Escopo: MVP vs. Backlog Pós-MVP

O escopo do MVP segue o recorte **Ciclo Completo Enxuto**: entrega a cadeia integral de valor com alta fidelidade de fundamentação e métricas essenciais por tópico, evitando diluição de foco.

| Capacidade / Domínio | No MVP (Obrigatório) | Pós-MVP (Explicitamente Fora do MVP) |
| :--- | :--- | :--- |
| **Gestão de Exames** | CRUD completo de exames (nome, instituição, banca, ano/alvo, idioma `exam.language`, formato de questão padrão e regras de pontuação). | Compartilhamento público de exames, templates comunitários, contas multiusuário/auth/JWT. |
| **Ementa / Edital** | Upload de PDF/MD/TXT (com seleção opcional de faixa de páginas `page_range`), extração assistida por IA para árvore hierárquica e **edição manual completa na UI** (criar, renomear, reordenar, mover, excluir nós). | Importação automática via scraping de sites de bancas, versionamento comparativo de editais entre anos. |
| **Bibliografia** | Upload de PDF/MD/TXT, deduplicação SHA-256, vínculo manual/sugerido a tópicos da ementa, rastreamento de processamento, visualização de status/chunks e exclusão segura. | Importação de áudio/vídeo/aulas gravadas, busca web ativa, anotações livres estilo PDF reader/highlighter. |
| **Provas Antigas** | Upload de PDF de prova + gabarito (embutido no PDF ou enviado em arquivo/texto separado), extração estruturada de questões, detecção de dependência visual (`has_visual_dependency`), **visualização e curadoria leve na UI** (editar enunciado/alternativas/gabarito/tópico e ativar/desativar questão). | Simulados montados diretamente com questões literais de provas antigas, geração/edição de imagens ou gráficos. |
| **Formatos de Questão** | **Apenas objetivas:** Múltipla Escolha (4 ou 5 alternativas configuráveis por exame) e Certo/Errado (com suporte opcional a penalidade por erro e resposta em branco). Renderização de Markdown, tabelas GFM e fórmulas LaTeX/KaTeX. | Questões discursivas/abertas com rubrica de correção, questões inéditas que dependam de geração de figuras/diagramas. |
| **Simulados e Escólios** | Configuração (tópicos da ementa, quantidade, dificuldade alvo, uso de *few-shot* de provas antigas), geração assíncrona com progresso em tempo real, player com temporizador opcional e marcação para revisão, submissão e **correção comentada alternativa por alternativa com escólios verificáveis** (obra, capítulo/seção, página e trecho literal). | Modo tutor/chat conversacional livre sobre a bibliografia, repetição espaçada (FSRS/SRS), flashcards, exportação para PDF/Anki. |
| **Histórico, Métricas e Custos** | Histórico de simulados realizados, taxa de acerto agregada por tópico da ementa (com rollup hierárquico) e painel enxuto de consumo de tokens/custo estimado de LLM por exame e diário. | Curvas de esquecimento preditivas, recomendações automáticas de cronograma de estudo. |
| **Testes e Observabilidade** | CI determinístico (\$0), cobertura travada, logs estruturados, rastreamento local de execuções agênticas e suíte offline de evals sob demanda (DeepEval). | Testes E2E de navegador com Playwright no CI, exportação OTLP para servidores externos (Langfuse/Phoenix). |

---

## 3. Regras de Negócio Críticas

### 3.1. Política Estrita de Fundamentação (*Ground-Truth First*)
1. **Lastro obrigatório:** 100% das questões geradas e persistidas em um simulado **devem** possuir pelo menos 1 citação bibliográfica vinculada a um `chunk_id` real existente no banco relacional e pertencente ao mesmo `exam_id`.
2. **Escólio completo:** cada questão gerada deve apresentar justificativa fundamentada tanto para a alternativa correta quanto para a refutação das alternativas incorretas (ou justificativa do item em Certo/Errado), referenciando explicitamente obra, capítulo/seção (quando disponível), página e trecho literal recuperado.
3. **Bloqueio por lacuna bibliográfica:** antes de iniciar a geração de um simulado, o sistema verifica se todos os tópicos selecionados possuem bibliografia indexada e ativa suficiente. Caso um ou mais tópicos não possuam chunks recuperáveis, a operação é **bloqueada com aviso explícito listando os tópicos descobertos**, impedindo geração baseada exclusivamente em conhecimento paramétrico do LLM.

### 3.2. Regras de Pontuação por Formato de Questão
Cada exame define sua configuração padrão (`question_format`, `options_count`, `wrong_answer_penalty`, `allow_blank`), herdada pelos simulados criados sob aquele exame:

| Formato | Valores de Resposta | Fórmula de Pontuação por Questão | Regra de Nota Final |
| :--- | :--- | :--- | :--- |
| **Múltipla Escolha (`multiple_choice`)** | `A`–`D` (`options_count = 4`) ou `A`–`E` (`options_count = 5`), ou `null` (em branco) | Acerto: `+1,0`; Erro: `0,0`; Em branco: `0,0`. | $\text{Nota Líquida} = \sum \text{pontos}$; $\text{Percentual} = \frac{\text{Acertos}}{\text{Total}} \times 100$. |
| **Certo / Errado (`true_false`)** | `TRUE`, `FALSE`, ou `null` (em branco quando `allow_blank = true`) | Acerto: `+1,0`; Em branco: `0,0`; Erro: `-wrong_answer_penalty` (padrão `0,0`; estilo Cebraspe configurável como `1,0`, ou frações como `0,5`). | $\text{Nota Líquida} = \max\left(0,\; \sum \text{pontos}\right)$ *(também registra pontuação bruta negativa para diagnóstico, se ocorrer)*. |

### 3.3. Política de Idioma do Conteúdo (`exam.language`)
- Cada exame declara o código BCP 47 de idioma alvo em `exam.language` (padrão `pt-BR`; exemplos válidos: `pt-BR`, `en-US`, `es-ES`).
- O conteúdo gerado pela camada agêntica (enunciado, alternativas, gabarito textual e escólios) deve respeitar estritamente `exam.language`, independentemente de os *system prompts* internos estarem redigidos em inglês.

---

## 4. Requisitos Funcionais (RF)

Todos os requisitos abaixo pertencem ao escopo fechado do MVP e possuem critérios de aceite verificáveis.

### 4.1. Gestão de Exames
| ID | Requisito | Critérios de Aceite (Given / When / Then) |
| :--- | :--- | :--- |
| **RF-01** | **CRUD de Exames:** o usuário deve poder criar, listar, visualizar, editar e excluir exames (nome, descrição, instituição, banca, ano/alvo, `language`, `default_question_format`, `options_count`, `wrong_answer_penalty`, `allow_blank`). | **Given** nenhum exame cadastrado, **When** o usuário cria um exame válido com formato `multiple_choice` e `options_count = 5`, **Then** o exame é persistido com `owner_id` local e listado no dashboard.<br>**Given** um exame com documentos, vetores e simulados, **When** o usuário exclui o exame, **Then** todos os registros relacionais dependentes e todos os pontos daquele `exam_id` no Qdrant são removidos, liberando blobs físicos órfãos. |

### 4.2. Gestão da Ementa / Edital
| ID | Requisito | Critérios de Aceite (Given / When / Then) |
| :--- | :--- | :--- |
| **RF-02** | **Importação Assistida de Ementa:** o usuário deve poder enviar um arquivo de ementa (PDF, Markdown ou TXT) informando opcionalmente `page_range` (ex.: `18-24`), disparando extração assíncrona hierárquica (Disciplina → Tópico → Subtópico). | **Given** um PDF de edital de 40 páginas onde o conteúdo programático está nas páginas 18–22, **When** o usuário envia o arquivo com `page_range = "18-22"`, **Then** apenas as páginas 18–22 são processadas pelo parser/extrator, os tópicos extraídos são persistidos em árvore (`syllabus_topics`) e vetorizados no Qdrant. |
| **RF-03** | **Edição Manual da Árvore da Ementa:** o usuário deve poder criar, renomear, editar descrição/código, reordenar, mover entre nós pais e excluir tópicos da ementa diretamente na UI. | **Given** uma árvore de ementa extraída com um subtópico classificado no pai errado, **When** o usuário move o subtópico para o pai correto e renomeia o título, **Then** a nova hierarquia é persistida no PostgreSQL e a representação vetorial do tópico no Qdrant é atualizada de forma consistente. |

### 4.3. Ingestão de Bibliografia e Provas Antigas
| ID | Requisito | Critérios de Aceite (Given / When / Then) |
| :--- | :--- | :--- |
| **RF-04** | **Ingestão de Bibliografia com Deduplicação:** o usuário deve poder enviar arquivos bibliográficos (PDF, MD, TXT) com metadados opcionais (título da obra, autor, vínculo inicial a `topic_ids`), respeitando deduplicação SHA-256 em 2 níveis. | **Given** um PDF já enviado anteriormente no mesmo `exam_id`, **When** o usuário tenta enviá-lo novamente no mesmo exame, **Then** a API recusa com erro `409 Conflict` identificando o documento existente.<br>**Given** o mesmo PDF enviado em um **segundo exame distinto**, **When** o upload ocorre, **Then** o blob físico é reutilizado sem duplicar espaço em disco e um novo registro `documents` é criado isoladamente para o segundo exame. |
| **RF-05** | **Indexação de Chunks para Escólios:** durante a ingestão bibliográfica, o sistema deve segmentar o texto preservando obra, capítulo/seção e página inicial/final, persistindo chunks no PostgreSQL e vetores híbridos (denso + BM25) no Qdrant, além de sugerir vínculos com tópicos da ementa quando não informados. | **Given** um livro PDF com sumário/capítulos ingerido com sucesso, **When** o job atinge status `ready`, **Then** cada chunk existe simultaneamente em `document_chunks` (com `page_start`, `page_end`, `chapter`, `work_title`) e no Qdrant com o mesmo `chunk_id`. |
| **RF-06** | **Ingestão de Provas Antigas com Gabarito Separado:** o usuário deve poder enviar um PDF de prova antiga informando ano/banca e fornecer o gabarito de três formas: embutido no próprio PDF, em um segundo arquivo anexo (PDF/TXT/CSV) ou colado como texto estruturado. | **Given** uma prova antiga em PDF e um segundo PDF contendo o gabarito oficial, **When** o usuário envia ambos vinculados, **Then** o pipeline extrai cada questão completa (1 ponto vetorial = 1 questão), associa o gabarito correspondente, marca `has_visual_dependency = true` nas questões dependentes de figura ausente e disponibiliza o lote na lista de provas antigas. |
| **RF-07** | **Curadoria Leve de Questões de Provas Antigas:** o usuário deve poder listar, filtrar (por documento, banca, ano, tópico, `has_visual_dependency`), editar campos (enunciado, alternativas, gabarito, tópicos vinculados) e ativar/desativar (`is_active`) questões extraídas de provas antigas. | **Given** uma questão extraída de prova antiga com gabarito anulado pela banca ou parsing imperfeito, **When** o usuário desativa (`is_active = false`) ou corrige o gabarito na UI, **Then** a atualização reflete imediatamente no PostgreSQL e no payload do Qdrant, impedindo que questões desativadas sejam usadas como *few-shot*. |
| **RF-08** | **Gestão e Rastreamento de Jobs Assíncronos:** toda operação de ingestão ou geração de simulado deve criar um job persistido, exibindo progresso incremental em tempo real (SSE) e permitindo cancelamento cooperativo ou inspeção de erro. | **Given** um livro em processamento pelo worker, **When** o usuário fecha e reabre o navegador durante o job, **Then** a UI recupera o estado atual via REST e retoma o stream SSE sem interromper o processamento. |

### 4.4. Geração, Aplicação e Correção de Simulados
| ID | Requisito | Critérios de Aceite (Given / When / Then) |
| :--- | :--- | :--- |
| **RF-09** | **Configuração e Pré-validação de Simulado:** o usuário deve configurar um simulado escolhendo 1 ou mais tópicos da ementa, quantidade de questões (`1` a `50`), formato (herdado do exame ou sobrescrito), nível de dificuldade (`easy`, `medium`, `hard`, `mixed`), opção de usar estilo de provas antigas (*few-shot*) e tempo limite opcional. | **Given** um tópico selecionado que não possui nenhum chunk bibliográfico indexado e ativo, **When** o usuário solicita gerar o simulado, **Then** a API retorna `422 Unprocessable Entity` listando exatamente os `topic_ids` sem cobertura bibliográfica e **não** enfileira job de geração. |
| **RF-10** | **Geração Agêntica com Revisão e Escólios Verificáveis:** o sistema deve gerar questões inéditas via RAG híbrido + *few-shot* de provas antigas ativas, submetê-las à revisão crítica (aderência à ementa, unicidade do gabarito e fidelidade dos escólios) e à validação programática de `chunk_id` antes de persistir o simulado como pronto. | **Given** um pedido válido de 10 questões sobre tópicos com bibliografia indexada, **When** o job conclui com status `ready`, **Then** todas as questões persistidas respeitam o formato/número de alternativas configurado, possuem gabarito único válido e ao menos 1 `question_citations` apontando para `document_chunks.id` existente daquele exame. |
| **RF-11** | **Execução de Simulado (Player):** o usuário deve responder o simulado em interface dedicada com renderização de Markdown, tabelas e fórmulas LaTeX/KaTeX, navegação entre questões, marcação de questão para revisão, temporizador opcional, salvamento incremental de respostas (rascunho) e submissão final. | **Given** um simulado em andamento (`in_progress`) com 10 questões, **When** o usuário marca respostas nas questões 1–4, recarrega a página e posteriormente finaliza o simulado, **Then** as respostas já marcadas permanecem salvas antes da submissão; após submeter (`completed`), as respostas ficam imutáveis e a nota é calculada conforme as regras da Seção 3.2. |
| **RF-12** | **Correção Detalhada com Escólios Interativos:** após submeter o simulado, o usuário deve visualizar nota geral, tempo decorrido, resumo de acertos/erros/brancos e, para cada questão, a explicação **alternativa por alternativa** acompanhada das citações bibliográficas verificáveis (obra, capítulo/seção, página e trecho literal expansível). | **Given** um simulado finalizado (`completed`), **When** o usuário abre a revisão da questão 3, **Then** a UI exibe a resposta marcada, o gabarito oficial, a justificativa de cada alternativa e cada citação bibliográfica com título da obra, localização (capítulo/página) e o texto literal recuperado de `document_chunks`. |

### 4.5. Histórico, Métricas e Transparência Operacional
| ID | Requisito | Critérios de Aceite (Given / When / Then) |
| :--- | :--- | :--- |
| **RF-13** | **Histórico e Métricas por Tópico da Ementa:** o usuário deve visualizar o histórico cronológico de simulados realizados por exame e um painel de desempenho agregado por tópico da ementa (total respondido, acertos, erros, brancos, taxa de acerto % e destaque de tópicos críticos abaixo de um limiar visual, ex.: `< 60%`). | **Given** dois simulados concluídos em um exame abrangendo os tópicos T1 e T2, **When** o usuário acessa o painel de métricas do exame, **Then** o sistema exibe a taxa de acerto consolidada por tópico folha e o rollup agregado nos tópicos pai da árvore da ementa. |
| **RF-14** | **Resumo de Consumo e Custos LLM:** o usuário deve visualizar o consumo acumulado de tokens e custo estimado em USD (diário atual frente ao teto `MAX_DAILY_COST_USD`, total por exame e detalhe por job/papel de agente). | **Given** jobs de ingestão e geração executados com chamadas registradas em `llm_usage_logs`, **When** o usuário consulta a visão de consumo, **Then** o painel exibe tokens de entrada/saída, taxa de acerto do cache de extração e custo estimado coerente com o somatório dos logs. |
| **RF-15** | **Inspeção de Traces de Execução Agêntica:** o usuário deve poder consultar via API/visão técnica os traces de execução de um job (etapas, `prompt_version`, chunks recuperados com scores, veredictos do Crítico e latências) para depuração de qualidade. | **Given** um job de geração concluído ou com falha, **When** o usuário consulta `GET /api/v1/jobs/{id}/traces`, **Then** são retornados em ordem cronológica os traces estruturados de cada execução de agente daquele job. |

---

## 5. Requisitos Não Funcionais (RNF)

| ID | Categoria | Especificação Quantificável / Verificável |
| :--- | :--- | :--- |
| **RNF-01** | **Orçamento de Memória (Sem GPU)** | O conjunto completo de contêineres no `docker-compose.yml` (`frontend`, `backend`, `worker`, `postgres`, `qdrant`) deve operar em **≤ 2,0 GB de RAM em repouso** e **≤ 3,5 GB de RAM em pico** sob ingestão de PDF extenso (até 500 páginas), sem carregar modelos locais de LLM, OCR neural ou embeddings em PyTorch/ONNX. |
| **RNF-02** | **Integridade de Fundamentação** | **100%** das questões geradas em simulados concluídos devem passar na verificação programática de chave estrangeira `question_citations.chunk_id -> document_chunks.id` pertencente ao mesmo `exam_id`. Taxa tolerada de citações inventadas: **0%**. |
| **RNF-03** | **Resiliência Assíncrona** | Nenhum endpoint HTTP síncrono executa parsing de PDF, embedding ou geração de simulado; toda requisição de operação longa retorna `202 Accepted` com `job_id` em **≤ 500 ms** (p95 local). Jobs sobrevivem a reinícios da API e fechamento do navegador. |
| **RNF-04** | **Latência Interativa de API** | Endpoints de leitura/CRUD simples (exames, árvore da ementa, histórico, salvamento de resposta) devem responder em **≤ 200 ms** (p95 local com até 10.000 chunks indexados no exame). |
| **RNF-05** | **Governança de Custos LLM** | O sistema deve respeitar tetos rígidos configuráveis (`MAX_COST_USD_PER_JOB` e `MAX_DAILY_COST_USD`), checados antes de cada etapa do pipeline no worker, abortando graciosamente com status `failed` e código de erro explícito (`budget_exceeded`) sem exceder o teto em loops descontrolados. |
| **RNF-06** | **Reprodutibilidade e Portabilidade** | Um comando (`docker compose up --build` ou `task up`) após preencher `.env` a partir de `.env.example` deve inicializar todo o ambiente (incluindo aplicação automática de migrations Alembic e criação/verificação da collection no Qdrant) em Linux/macOS/WSL2 sem dependências globais de Python ou Node no host. |
| **RNF-07** | **Segurança e Privacidade Local** | Portas de serviços no `docker-compose.yml` publicadas por padrão apenas em `127.0.0.1`; segredos exclusivamente via `.env` (gitignored), nunca armazenados em banco ou emitidos em logs (redaction obrigatório); bibliografia e PDFs armazenados apenas em volume Docker local fora do Git; `CORS_ORIGINS` restrito explicitamente. |
| **RNF-08** | **Segurança de Evolução de Embeddings** | A aplicação deve persistir `embedding_model` e `embedding_dimensions` ativos (`system_embedding_config`) e falhar explicitamente no startup (*fail-fast*) caso haja divergência com o `.env`, impedindo mistura silenciosa de vetores incompatíveis e oferecendo reindexação a partir de `document_chunks`. |
| **RNF-09** | **Determinismo e Custo Zero no CI** | 100% da suíte de testes do CI (unitários + integração) deve executar sem acesso a APIs pagas de LLM/embeddings (custo **\$0**), com cobertura mínima de **≥ 80% no Backend** e **≥ 70% no Frontend** (excluindo código autogerado e primitivos de UI de terceiros). |
| **RNF-10** | **Manutenibilidade e Contrato Único** | Backend e Frontend compartilham um único contrato OpenAPI gerado do FastAPI; qualquer divergência entre backend e tipos TypeScript gerados deve falhar o CI automaticamente. |
| **RNF-11** | **Preparação Multiusuário** | Todas as consultas de domínio e filtros vetoriais devem incluir `owner_id` desde o MVP, garantindo que a introdução futura de autenticação (JWT/OAuth) exija alterações apenas na camada de identidade (`get_current_user_id`), sem migração destrutiva de schema relacional ou vetorial. |
