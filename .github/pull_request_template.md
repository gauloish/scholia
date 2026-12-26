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
