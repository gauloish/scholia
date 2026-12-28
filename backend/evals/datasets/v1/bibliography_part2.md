# Capítulo 4 — Consistência, Quórum e Teorema CAP

## 4.1 Teorema CAP e Tolerância a Partições

Em sistemas distribuídos replicados sujeitos a falhas de rede, o Teorema CAP estabelece que, na presença de uma partição de rede ($P$), o sistema deve escolher entre preservar consistência linearizável ($C$) — recusando ou bloqueando operações que possam retornar dados obsoletos — ou preservar disponibilidade ($A$), garantindo que todo nó não falho responda mesmo que os dados entre partições divirjam temporariamente. Como partições de rede são inevitáveis em redes reais, o trade-off arquitetural prático ocorre entre CP e AP durante falhas de conectividade.

## 4.2 Leitura e Escrita por Quórum Estrito

Em bancos de dados distribuídos com fator de replicação $N$, cada operação de escrita exige confirmação de $W$ réplicas e cada leitura consulta $R$ réplicas. Para garantir interseção obrigatória entre o conjunto de escrita mais recente e o conjunto de leitura — assegurando consistência forte de leitura do valor mais atualizado — a configuração deve satisfazer a desigualdade de quórum estrito:

$$
R + W > N
$$

Quando $R + W \le N$, o sistema opera sob quórum relaxado (sloppy quorum), oferecendo menor latência e maior tolerância a falhas simultâneas, porém admitindo leituras temporariamente obsoletas (consistência eventual) até que processos de anti-entropia ou read-repair converjam o estado das réplicas.

# Capítulo 5 — Recuperação de Falhas, Idempotência e Backoff Exponencial

## 5.1 Idempotência e Chaves de Deduplicação

Em filas assíncronas com semântica de entrega ao menos uma vez (*at-least-once delivery*), o mesmo comando pode ser reentregue após timeouts ou quedas de workers. Para evitar efeitos colaterais duplicados, consumidores devem implementar operações idempotentes apoiadas por restrições de unicidade no banco de dados (por exemplo, `ON CONFLICT DO UPDATE` ou chaves de idempotência únicas por transação).

## 5.2 Backoff Exponencial com Jitter

Quando chamadas remotas falham por indisponibilidade transitória (HTTP 429 ou 5xx), retentativas imediatas sincronizadas causam tempestades de requisições (*thundering herd*). O algoritmo de backoff exponencial com jitter espaça cada nova tentativa $n \ge 1$ de acordo com:

$$
t_n = t_0 \cdot 2^{n-1} + \epsilon
$$

em que $t_0$ é o atraso base inicial e $\epsilon \sim U(0, j)$ representa um componente aleatório (*jitter*) que dessincroniza clientes concorrentes. Erros definitivos de validação ou violação de orçamento (`budget_exceeded`) não devem ser retentados, transitando imediatamente para estado de falha terminal.

# Chapter 6 — Hybrid Vector Retrieval and Reciprocal Rank Fusion

## 6.1 Combining Dense Semantics with Sparse Lexical Matching

Dense neural embeddings capture semantic similarity across paraphrases and conceptual queries, but they can struggle to rank exact identifiers, legal statute numbers (such as "Art. 37, § 6º"), error codes, or rare domain acronyms. Conversely, sparse lexical retrieval methods such as BM25 excel at exact term matching with Inverse Document Frequency (IDF) weighting, yet fail when the query and passage use different synonyms.

Hybrid retrieval resolves this trade-off by querying both a dense vector index and a sparse BM25/IDF index concurrently within the same tenant-scoped collection (filtered strictly by `owner_id` and `exam_id`) and fusing the ranked candidate lists.

## 6.2 Reciprocal Rank Fusion (RRF)

Reciprocal Rank Fusion merges heterogeneous ranking lists without requiring score normalization across cosine similarity and unbounded BM25 weights. Given a set of rankers $R$ and a damping constant $k$ (canonically $k = 60$), the fused score for a candidate document $d$ is defined as:

$$
\text{RRF}(d) = \sum_{r \in R} \frac{1}{k + \text{rank}_r(d)}
$$

Because RRF depends only on ordinal rank positions rather than raw score magnitudes, a chunk ranked highly by both dense semantic search and sparse lexical search rises reliably to the top of the fused context window while mitigating outlier bias from any single retriever.
