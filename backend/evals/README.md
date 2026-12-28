# Avaliações Offline de Qualidade de IA (DeepEval + Golden Dataset)

Este diretório contém a suíte de avaliação offline da qualidade de recuperação (RAG híbrido) e geração agêntica de questões com escólios verificáveis do **Scholia**, conforme especificado em [`docs/specs/07-engineering-governance-and-testing.md`](../../docs/specs/07-engineering-governance-and-testing.md) (§8).

## Isolamento de Custo Zero no CI (`RNF-09`)

- Esta suíte **nunca** é executada automaticamente no GitHub Actions ou via `task test` (`pytest` restringe `testpaths = ["tests"]`).
- A dependência `deepeval` reside exclusivamente no *dependency group* isolado `[dependency-groups].eval` em `backend/pyproject.toml` e **nunca** é instalada na imagem Docker de produção (`uv sync --locked --no-dev`).

## Golden Dataset Sintético (`datasets/v1/`)

Conteúdo original e livre de copyright cobrindo português técnico/jurídico (`pt-BR`) e inglês técnico (`en-US`):

- `syllabus.md`: 2 disciplinas e 6 tópicos folha (`1.1`–`1.3` em Direito Administrativo e `2.1`–`2.3` em Sistemas Distribuídos / Recuperação Híbrida).
- `bibliography_part1.md` e `bibliography_part2.md`: capítulos, seções, artigos numerados e fórmulas em LaTeX (`$$...$$`).
- `past_exam.md` e `answer_key.txt`: 4 questões de múltipla escolha + 2 itens Certo/Errado (Cebraspe).
- `retrieval_ground_truth.json`: 7 consultas mapeadas aos capítulos e trechos de referência esperados.

## Métricas e Limiares

| Métrica | Implementação | Limiar Alvo |
| :--- | :--- | :---: |
| **Retrieval Recall@6** | Recall@6 determinístico + DeepEval `ContextualRecallMetric` | `>= 0.85` |
| **Citation Faithfulness** | DeepEval `FaithfulnessMetric` | `>= 0.90` |
| **Syllabus Alignment** | DeepEval `GEval` (rubrica versionada `v1`) | `>= 0.90` |
| **Answer Uniqueness & Quality** | DeepEval `GEval` (rubrica versionada `v1`) | `>= 0.90` |

## Como Executar Manualmente

1. Configure as chaves de API reais no arquivo `.env` da raiz (ex.: `OPENAI_API_KEY` e/ou `GEMINI_API_KEY`, além de opcionalmente `EVAL_JUDGE_MODEL`).
2. Execute a bateria completa sob o grupo isolado `eval`:

```bash
task eval
```

Ao término da execução, os relatórios detalhados são salvos automaticamente em `backend/evals/reports/` (diretório gitignored) no formato:

- `eval_<timestamp>_<prompt_version>.json`
- `eval_<timestamp>_<prompt_version>.md`
