---
tipo: adr
area: patrimonio
status: implementado
versao: 1.2
atualizado: 2026-12-21
relacionados:
  - "[[../specs/patrimonio-liquido]]"
  - "[[../specs/migracao-banco-v2]]"
tags: [adr, "area/patrimonio", "status/implementado"]
---

# ADR-0025 — Retratos mensais de patrimônio

> [!info] Status
> **implementado** · versão: `1.2` · área: `patrimonio` · atualizado em 2026-12-21 · relacionados: [[../specs/patrimonio-liquido]], [[../specs/migracao-banco-v2]]

## Contexto

Saldos contratuais e indexadores mudam com o tempo. O saldo devedor atual nem sempre permite recuperar o principal de uma competência passada.

## Decisão

A consulta grava, só quando há cobertura suficiente, o último total consolidado observado por usuário e competência. Preserva a data observada e o indicador de estimativa. A captura usa uma chave única e uma ordenação de leitura para impedir que uma consulta mais antiga sobrescreva um retrato novo.

As competências anteriores sem retrato são reconstruídas apenas quando há dados suficientes. A visualização distingue as reconstruções das observações gravadas e preserva lacunas. A leitura dos dados locais termina antes das consultas de cotação e da gravação do agregado.

Os fechamentos reconstruídos ficam na mesma tabela com origem própria. A atualização manual substitui apenas reconstruções. Para valorar lotes históricos, prefere-se o retrato do mês quando a posição é compatível, com custo remanescente como estimativa sem série de preços. Cotações de fechamento da PTAX são consultadas em lote por moeda e reutilizam o cache público do app.

Cada reconstrução registra a versão da regra de cálculo. Quando a regra de cobertura muda, a próxima consulta ignora as reconstruções incompatíveis e grava os fechamentos recalculados dos meses cobertos. Observações gravadas têm ciclo próprio.

## Alternativas

- Aplicar a composição atual a todos os meses. Produziria valores históricos que o app não consegue comprovar.
- Gravar em toda mutação financeira. Aumentaria o custo das operações mesmo para quem não usa a aba.

## Changelog

- `1.2` — 2026-12-21 — Versiona as reconstruções para reapuração segura após mudanças na cobertura.
- `1.1` — 2026-12-21 — Persiste reconstruções, registra sua origem e reutiliza cotações públicas por moeda.
- `1.0` — 2026-12-21 — Adota observação mensal sob demanda e reconstrução com cobertura explícita.

## Relacionados

- [[../specs/patrimonio-liquido]]
- [[../specs/migracao-banco-v2]]
