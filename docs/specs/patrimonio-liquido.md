---
tipo: spec
area: patrimonio
status: implementado
versao: 1.5
atualizado: 2026-12-21
relacionados:
  - "[[relatorios]]"
  - "[[investimentos-portfolio]]"
  - "[[emprestimos-quitacao]]"
tags: [spec, "area/patrimonio", "status/implementado"]
---

# Patrimônio líquido no Resumo Financeiro

> [!info] Status
> **implementado** · versão: `1.5` · área: `patrimonio` · atualizado em 2026-12-21 · relacionados: [[relatorios]], [[investimentos-portfolio]], [[emprestimos-quitacao]]

## Problema

Saldos, investimentos e dívidas estão em telas distintas. O usuário precisa ver o patrimônio líquido financeiro registrado no app e acompanhar sua evolução.

## Usuário

Pessoa que acompanha contas, investimentos ou passivos no app.

## Jornada

1. Abrir **Resumo Financeiro → Patrimônio**.
2. Conferir patrimônio líquido, contas, investimentos e dívidas na data atual.
3. Explorar a evolução dos últimos 12 meses e a composição por moeda, com a taxa usada na conversão.

## Regras

- O total em BRL soma saldos positivos e posições valorizadas pelo Portfólio e deduz dívidas. O caixa usa o saldo efetivo das contas acompanhadas, incluindo os lançamentos até a data de referência. As parcelas a pagar e os pagamentos ainda pendentes vinculados a contratos são representados no passivo até a liquidação. Saldos negativos compõem as dívidas por conta, antes da agregação por moeda.
- As dívidas incluem faturas líquidas em aberto, inclusive em cartões arquivados, parcelas identificadas ainda não liquidadas, saldo principal disponível de empréstimos acompanhados e saldo registrado de rotativo descoberto. Sem principal atualizado, usa-se a estimativa do contrato ou, se indisponível, o compromisso nominal identificado como aproximação.
- Pagamento registrado liquida a fatura de origem e reduz o caixa uma vez. O saldo residual passa a compor a fatura de destino. Quando o rotativo tem residual identificado em fatura em aberto, a fatura prevalece como passivo. Em registros legados sem vínculo direto, só entra a parte que excede o saldo aberto do mesmo cartão, com sinalização de estimativa. Parcelas com vínculo válido a empréstimos ou a rotativo são representadas pelo contrato. O vínculo de uma parcela de empréstimo também identifica as demais parcelas da mesma série. Cheque especial sem vínculo individual é comparado com os saldos negativos já contabilizados por moeda. Apenas o excedente entra como dívida adicional, com sinalização de estimativa.
- A conversão usa a última PTAX de venda do Banco Central publicada até cada data de referência. Exibe a data do boletim e reutiliza cotações oficiais gravadas localmente em caso de falha de rede. Na ausência de qualquer cotação aplicável, os cartões exibem o subtotal identificado e a tabela preserva os valores nativos.
- A evolução usa observações registradas e reconstrói os meses anteriores ausentes com os movimentos e compromissos do app. A carteira considera apenas posições já adquiridas e resgates e encerramentos ocorridos até a data. Usa o retrato mensal compatível ou, na ausência dele, o custo remanescente como estimativa. Empréstimos usam o principal datado quando aplicável ou estimam o saldo revertendo os pagamentos contratuais posteriores conhecidos. O rotativo usa as condições datadas disponíveis. As estimativas e as lacunas são identificadas.
- A consulta armazena os fechamentos reconstruídos com cobertura disponível e reutiliza esses meses em visitas posteriores. **Atualizar** recalcula as reconstruções a partir dos registros atuais e mantém as observações gravadas.
- O histórico consolidado começa na primeira competência com movimentação efetiva em conta ou com saldo inicial apropriado a uma conta cadastrada. Se houver contas sem movimentação, usa o início de seu acompanhamento. Na ausência de contas, usa o início cadastrado do acompanhamento de cartões ou contratos. As datas de aquisição de posições iniciais e as compras de cartão importadas retroativamente não antecipam a cobertura do caixa. Posições adquiridas antes desse marco continuam compondo os meses cobertos.
- Reconstruções excluem lançamentos arquivados que foram retirados do saldo, inclusive correções de importação e parcelas arquivadas. Observações já registradas preservam seus dados. Fechamentos reconstruídos por uma regra anterior incompatível são recalculados automaticamente nas competências cobertas.
- A reconstrução usa a prestação SAC histórica recuperada. Se falta o valor contratual de uma parcela revertida, usa o desembolso como aproximação nominal e sinaliza a dívida como estimada.
- **Passivos do patrimônio** abre o detalhamento por moeda, com valores de faturas líquidas, parcelas avulsas em conta, contratos, saldos bancários negativos e rotativos efetivamente incluídos no total. Os valores estimados são identificados. Em cartões, o detalhamento mostra as faturas por competência.
- O detalhamento também apresenta **Parcelas em aberto na Situação** por moeda, usando o mesmo cálculo daquele indicador. Situação acompanha compras parceladas pendentes. Patrimônio usa o saldo devedor dos contratos vinculados e também inclui os demais passivos financeiros registrados.

## API e dados

- `GET /api/cockpit/net-worth` autenticado, com posição atual, totais por moeda, composição dos passivos, comparação com as parcelas da Situação, cobertura, data da PTAX e série mensal. O parâmetro `refresh=1` refaz as reconstruções.
- `net_worth_monthly_snapshots` armazena o total disponível de cada mês por usuário, em centavos, com data, origem, versão do cálculo e indicador de estimativa. As cotações públicas do Banco Central reutilizam o cache persistente de cotações.

## Critérios de aceite

1. A posição do usuário apresenta os três componentes e o patrimônio líquido em BRL.
2. Pagamento de cartão, residual e rotativo vinculado não duplicam o mesmo passivo.
3. Parcelas vinculadas e saldo bancário negativo com monitoramento de cheque especial são deduplicados conforme as regras acima.
4. A PTAX de venda mais recente até a data de referência permite a conversão e exibe a data do boletim. Sem taxa remota, reutiliza o cache oficial e, na ausência de taxa aplicável, apresenta um subtotal identificado.
5. A evolução mostra 12 competências com observações, reconstruções ou lacunas identificadas.
6. A aba carrega sob demanda e mantém navegação por teclado, privacidade e estados de carregamento, erro e vazio.
7. A API e os retratos ficam isolados por usuário.
8. Meses anteriores sem capturas do Portfólio podem ser estimados pelo custo remanescente dos ativos naquela data, incluindo o efeito de resgates e encerramentos.
9. Reconstruções com cobertura são persistidas e reutilizadas até a próxima atualização manual. Observações registradas são preservadas.
10. O gráfico destaca os valores reconstruídos como estimativas, preserva lacunas e mantém os valores mensais disponíveis em tabela.
11. Competências anteriores ao início da cobertura ficam sem valor, mesmo quando existem datas anteriores de aquisição ou compras de cartão. A primeira competência coberta inclui o patrimônio acumulado existente na data.
12. Lançamentos arquivados ficam fora dos fechamentos reconstruídos, inclusive quando a data de arquivamento é posterior à competência.
13. Retratos reconstruídos com uma versão anterior incompatível ficam fora da resposta e são recalculados ao consultar as competências cobertas. Observações válidas continuam disponíveis.
14. Ao clicar em **Passivos do patrimônio**, abre-se um painel com as origens dos valores que compõem o total e a comparação com **Parcelas em aberto na Situação** por moeda. O total convertido segue a PTAX da posição.
15. O painel pode ser fechado pelo teclado, restaura o foco ao indicador e respeita o modo privacidade.

## Plano de implementação

- [x] Consolidar dados do caixa, cartões, parcelas, empréstimos e carteira, com câmbio e deduplicação no backend. Fecha 1 a 4 e 7.
- [x] Persistir retratos mensais e reconstruir competências cobertas. Fecha 5 e 7.
- [x] Integrar a aba e validar apresentação e regras financeiras. Fecha 1 a 7.
- [x] Consultar e armazenar as taxas oficiais por data, com subtotal em caso de ausência. Fecha 4.
- [x] Reconstruir carteira e contratos por competência e persistir a origem das posições mensais. Fecha 5 e 7 a 9.
- [x] Revisar gráfico, data do câmbio e indicadores de estimativa. Fecha 4, 6 e 10.
- [x] Restringir o histórico à cobertura do caixa, excluir correções arquivadas e recalcular os fechamentos afetados. Fecha 11 a 13.
- [x] Derivar o detalhamento a partir dos passivos que entram no total e consultar as parcelas da Situação na mesma leitura. Fecha 14.
- [x] Apresentar e validar o painel de composição e a atualização da homologação local. Fecha 12 a 15.

## Changelog

- `1.5` — 2026-12-21 — Reaplica a estimativa nominal quando a migração remove atribuições SAC com ordem indeterminada.
- `1.4` — 2026-12-21 — Recalcula o histórico com as parcelas SAC recuperadas.
- `1.3` — 2026-12-21 — Detalha os passivos do patrimônio e mostra o valor de parcelas em aberto da Situação.
- `1.2` — 2026-12-21 — Limita a cobertura histórica e exclui movimentos arquivados das reconstruções.
- `1.1` — 2026-12-21 — Usa PTAX publicada e cacheada, reconstrói e persiste a evolução mensal e aprimora o gráfico.
- `1.0` — 2026-12-21 — Implementa a aba Patrimônio, cobertura mensal e deduplicação.

## Relacionados

- [[relatorios]]
- [[investimentos-portfolio]]
- [[emprestimos-quitacao]]
