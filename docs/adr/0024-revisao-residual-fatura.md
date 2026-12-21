---
tipo: adr
area: cartoes
status: implementado
versao: 1.0
atualizado: 2026-12-21
relacionados:
  - "[[../specs/cartoes]]"
  - "[[../specs/migracao-banco-v2]]"
tags: [adr, "area/cartoes", "status/implementado"]
---

# ADR-0024 — Vínculo e revisão do saldo transferido de fatura

> [!info] Status
> **implementado** · versão: `1.0` · área: `cartoes` · atualizado em 2026-12-21 · relacionados: [[../specs/cartoes]], [[../specs/migracao-banco-v2]]

## Contexto

O pagamento parcial produz um débito na conta e transfere o saldo a outra fatura. Esse saldo também serve de base ao acompanhamento do rotativo. A correção precisa preservar o valor efetivamente pago e identificar qual lançamento e qual base de juros podem ser atualizados juntos.

## Decisão

O pagamento guarda a referência ao lançamento residual. Para registros anteriores, o rotativo ativo deve apontar para um lançamento cujo cartão, descrição de origem, data e valor coincidam. O vínculo é persistido somente quando a revisão é aberta com essas verificações satisfeitas.

A revisão é permitida enquanto a fatura de destino está sem pagamento e o rotativo ainda conserva o valor e a data-base do residual, sem pagamento posterior reconhecido. A interface confirma a prévia e o backend a revalida dentro da transação que corrige o saldo. O histórico do rotativo recebe uma nova entrada para a base corrigida, preservando as condições vigentes.

## Alternativas

- Identificar o residual apenas pelo texto. O texto pode ser alterado ou repetido e é insuficiente para atualizar um lançamento histórico.
- Reprocessar a cadeia de faturas. Faturas e juros já fechados dependem do demonstrativo do emissor, que precisa ser conferido antes de qualquer correção dessas competências.

## Changelog

- `1.0` — 2026-12-21 — Registra o vínculo explícito e as condições para corrigir saldo e projeção do rotativo.

## Relacionados

- [[../specs/cartoes]]
- [[../specs/migracao-banco-v2]]
