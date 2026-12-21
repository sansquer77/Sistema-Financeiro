import { destroyChart, renderChart, chartToken, continuousAreaFill } from "./chart-adapter.js";
import { stateMarkup } from "./dom-utils.js";

const MONTH_SOURCE = {
  snapshot: "Registrado",
  reconstructed: "Reconstruído",
  current: "Atual",
  missing: "Sem dados suficientes",
  before_coverage: "Antes do acompanhamento",
};
const DEBT_LABELS = {
  card_invoices: "Faturas de cartão",
  installments: "Parcelas avulsas em conta",
  loans: "Empréstimos e financiamentos",
  negative_balances: "Saldos bancários negativos",
  revolving: "Rotativo em aberto",
  overdrafts: "Cheque especial adicional",
};

export function createNetWorthView({ elements, services, formatters }) {
  const { panel } = elements;
  const { api } = services;
  const { formatDate, formatMonthLabel, formatMonthShortLabel, formatMoney, escapeHtml } = formatters;
  const body = panel.querySelector("[data-net-worth-content]");
  let request = null;
  let generation = 0;
  let loadedAt = 0;
  const money = (cents, currency = "BRL") => cents == null ? "—" : escapeHtml(formatMoney(cents / 100, currency));
  const amount = (cents, currency) => `<span class="money-value">${money(cents, currency)}</span>`;
  const tone = (cents) => cents > 0 ? "positive" : cents < 0 ? "negative" : "";

  panel.querySelector("[data-net-worth-refresh]").addEventListener("click", () => show({ refresh: true }));

  function show({ refresh = false } = {}) {
    if (request || (!refresh && Date.now() - loadedAt < 30_000)) return request;
    const requestGeneration = generation;
    clearChart();
    body.querySelector("[data-net-worth-debt-dialog]")?.close?.();
    panel.setAttribute("aria-busy", "true");
    body.innerHTML = stateMarkup("Consolidando saldos, investimentos e dívidas.", { kind: "loading" });
    request = api(refresh ? "/api/cockpit/net-worth?refresh=1" : "/api/cockpit/net-worth")
      .then((model) => {
        if (requestGeneration !== generation) return;
        render(model);
        loadedAt = Date.now();
      })
      .catch(() => {
        if (requestGeneration !== generation) return;
        loadedAt = Date.now();
        body.innerHTML = stateMarkup("Não foi possível carregar o patrimônio. Use Atualizar para tentar de novo.", { kind: "error" });
      })
      .finally(() => {
        if (requestGeneration !== generation) return;
        panel.setAttribute("aria-busy", "false");
        request = null;
      });
    return request;
  }

  function render(model) {
    const { totals_brl: totals, subtotal_brl: subtotal, by_currency: currencies, history, estimated, missing, missing_fx: missingFx } = model;
    if (!model.has_data && !history.some((point) => point.net_worth_cents != null)) {
      body.innerHTML = stateMarkup("Cadastre contas, investimentos ou dívidas para acompanhar seu patrimônio.", { kind: "empty" });
      return;
    }
    const notices = [
      missingFx.length ? `PTAX indisponível para ${missingFx.join(", ")}. Consulte os valores na moeda original.` : "",
      missing.length ? "Há componentes sem cobertura suficiente para consolidar o total." : "",
      estimated.includes("investments") ? "Parte da carteira usa valor estimado pelo Portfólio." : "",
      estimated.includes("debts") ? "Parte das dívidas usa principal estimado ou compromisso nominal." : "",
      estimated.includes("overdraft") ? "O cheque especial foi comparado com os saldos negativos na mesma moeda." : "",
      estimated.includes("card_overlap") ? "O rotativo sem vínculo direto foi comparado com o saldo aberto do mesmo cartão." : "",
    ].filter(Boolean);
    const metrics = totals || subtotal;
    const hasDebtDetail = Array.isArray(model.debt_breakdown);
    const chartHistory = history.filter((point) => point.source !== "before_coverage");
    const showSubtotal = !chartHistory.some((point) => point.net_worth_cents != null)
      && chartHistory.some((point) => point.partial_net_worth_cents != null);
    const chartValues = chartHistory.map((point) => (showSubtotal ? point.partial_net_worth_cents : point.net_worth_cents) ?? null);
    const hasSeries = chartValues.some((value) => value != null);
    const hasEstimates = chartHistory.some((point, index) => point.estimated && chartValues[index] != null);
    const chartPeriod = chartHistory.length && chartHistory.length < history.length
      ? `desde ${escapeHtml(formatMonthLabel(chartHistory[0].month))}` : "últimos 12 meses";
    const rateLabel = (row) => row.currency === "BRL" || row.fx_micros == null ? "—" : `
      ${escapeHtml((row.fx_micros / 1_000_000).toLocaleString("pt-BR", { minimumFractionDigits: 4, maximumFractionDigits: 6 }))}
      ${row.fx_date ? `<small>${escapeHtml(formatDate(row.fx_date))}</small>` : ""}`;
    const historyRows = history.map((point) => {
      const value = point.net_worth_cents ?? point.partial_net_worth_cents;
      const source = point.partial_net_worth_cents != null ? "Subtotal" : MONTH_SOURCE[point.source] || "—";
      const provenance = [source, value != null && point.estimated ? "Estimativa" : "",
        value != null && point.as_of ? escapeHtml(formatDate(point.as_of)) : ""].filter(Boolean).join(" · ");
      return `<tr><th scope="row">${escapeHtml(formatMonthLabel(point.month))}</th>
        <td>${amount(value)}</td><td>${provenance}</td></tr>`;
    }).join("");
    body.innerHTML = `
      <p class="net-worth-reference muted-copy">Posição em ${escapeHtml(formatDate(model.as_of))}${estimated.length ? " · Inclui estimativas" : ""}${!totals && subtotal ? " · Subtotal em reais" : ""}</p>
      <dl class="net-worth-metrics">
        <div><dt>${!totals && subtotal ? "Patrimônio líquido parcial" : "Patrimônio líquido"}</dt><dd class="${tone(metrics?.net_worth)}">${amount(metrics?.net_worth)}</dd></div>
        <div><dt>Saldos em contas</dt><dd>${amount(metrics?.cash)}</dd></div>
        <div><dt>Investimentos</dt><dd>${amount(metrics?.investments)}</dd></div>
        <div><dt>Passivos do patrimônio</dt><dd>${hasDebtDetail ? `
          <button class="net-worth-debt-trigger" type="button" aria-haspopup="dialog" data-net-worth-debt-open>
            ${amount(metrics?.debts)}<span>Ver composição</span>
          </button>` : amount(metrics?.debts)}</dd></div>
      </dl>
      ${hasDebtDetail ? debtDialogMarkup(model, metrics) : ""}
      ${notices.map((notice) => `<p class="muted-copy">${escapeHtml(notice)}</p>`).join("")}
      <section class="net-worth-card net-worth-evolution">
        <div class="net-worth-chart-heading">
          <div><h3>Evolução mensal</h3>
            <p class="muted-copy">${showSubtotal ? "Subtotal em reais" : "Patrimônio líquido em reais"} · ${chartPeriod}</p>
          </div>
          ${hasEstimates ? '<span class="net-worth-estimate-key muted-copy">Estimativa</span>' : ""}
        </div>
        <div class="net-worth-chart" data-net-worth-chart aria-hidden="true"${hasSeries ? "" : " hidden"}></div>
        ${hasSeries ? '<p class="net-worth-chart-private muted-copy">Gráfico oculto no modo privacidade.</p>'
      : '<p class="muted-copy">Ainda não há valores mensais para exibir no gráfico.</p>'}
        <details>
          <summary>Ver valores por mês</summary>
          <div class="net-worth-table-scroll"><table class="net-worth-table">
            <thead><tr><th scope="col">Mês</th><th scope="col">Patrimônio líquido</th><th scope="col">Origem</th></tr></thead>
            <tbody>${historyRows}</tbody>
          </table></div>
        </details>
      </section>
      <section class="net-worth-card">
        <h3>Patrimônio por moeda</h3>
        <div class="net-worth-table-scroll"><table class="net-worth-table">
          <thead><tr><th scope="col">Moeda</th><th scope="col">Contas</th><th scope="col">Investimentos</th><th scope="col">Dívidas</th>
            <th scope="col">Patrimônio líquido</th><th scope="col">Em reais</th><th scope="col">PTAX de venda</th></tr></thead>
          <tbody>${currencies.map((row) => `<tr>
            <th scope="row">${escapeHtml(row.currency)}</th>
            ${["cash", "investments", "debts", "net_worth"].map((field) => `<td>${amount(row[field], row.currency)}</td>`).join("")}
            <td>${amount(row.net_worth_brl)}</td><td class="net-worth-rate">${rateLabel(row)}</td>
          </tr>`).join("")}</tbody>
        </table></div>
        ${currencies.length ? "" : '<p class="muted-copy">Sem valores atuais por moeda.</p>'}
      </section>`;
    if (hasDebtDetail) bindDebtDialog();
    if (!hasSeries) return;
    const host = body.querySelector("[data-net-worth-chart]");
    const dates = chartHistory.map((point) => formatMonthShortLabel(point.month));
    const compact = new Intl.NumberFormat("pt-BR", {
      style: "currency", currency: "BRL", notation: "compact", maximumFractionDigits: 1,
    });
    const line = chartToken("--chart-6", "#3b82f6");
    const estimatedPoint = chartToken("--warning", "#f59e0b");
    const surface = chartToken("--panel", "#fff");
    renderChart(host, {
      chart: { type: "area", height: 290, fontFamily: "inherit" },
      series: [{ name: showSubtotal ? "Subtotal" : "Patrimônio líquido", data: chartValues }],
      colors: [line],
      fill: continuousAreaFill(0.24, 0.025),
      stroke: { curve: "straight", width: 3, dashArray: showSubtotal ? 5 : 0 },
      markers: {
        size: 4, strokeColors: surface, strokeWidth: 2,
        discrete: chartHistory.flatMap((point, index) => point.estimated && chartValues[index] != null
          ? [{ seriesIndex: 0, dataPointIndex: index, fillColor: estimatedPoint, strokeColor: surface, size: 5 }]
          : []),
      },
      grid: { strokeDashArray: 4 },
      xaxis: { categories: dates, axisBorder: { show: false }, axisTicks: { show: false } },
      yaxis: { tickAmount: 4, labels: { formatter: (value) => compact.format(value / 100) } },
      tooltip: { y: {
        formatter: (value, { dataPointIndex } = {}) =>
          `${formatMoney(value / 100, "BRL")}${chartHistory[dataPointIndex]?.estimated ? " · Estimativa" : ""}`,
      } },
    });
  }

  function debtDialogMarkup(model, metrics) {
    const cockpit = Object.entries(model.cockpit_installments_by_currency || {});
    return `
      <dialog class="net-worth-debt-dialog" aria-labelledby="netWorthDebtTitle" data-net-worth-debt-dialog>
        <div class="net-worth-debt-shell">
          <header>
            <div>
              <h2 id="netWorthDebtTitle">Composição dos passivos</h2>
              <p class="muted-copy">Posição em ${escapeHtml(formatDate(model.as_of))}</p>
            </div>
            <form method="dialog"><button class="icon-button" type="submit" aria-label="Fechar composição" autofocus>×</button></form>
          </header>
          <section class="net-worth-debt-comparison">
            <div><span>${model.totals_brl ? "Total em reais" : "Subtotal em reais"}</span><strong>${amount(metrics?.debts)}</strong></div>
            <div><span>Parcelas em aberto na Situação</span><strong>${cockpit.length
              ? cockpit.map(([currency, cents]) => amount(cents, currency)).join(" · ") : amount(0)}</strong></div>
          </section>
          <p class="muted-copy">A Situação soma as parcelas pendentes. O Patrimônio considera o saldo dos contratos vinculados e também inclui faturas, saldos negativos e rotativos registrados.</p>
          ${model.debt_breakdown.length ? model.debt_breakdown.map(renderDebtCurrency).join("")
            : '<p class="muted-copy">Nenhum passivo identificado na posição atual.</p>'}
        </div>
      </dialog>`;
  }

  function renderDebtCurrency(row) {
    return `
      <section class="net-worth-debt-currency">
        <h3>${escapeHtml(row.currency)} <strong>${amount(row.amount_cents, row.currency)}
          ${row.currency !== "BRL" && row.amount_brl_cents != null ? ` · ${amount(row.amount_brl_cents)}` : ""}</strong></h3>
        ${row.groups.map((group) => `
          <details class="net-worth-debt-group">
            <summary><span>${DEBT_LABELS[group.kind] || "Passivos registrados"}</span>
              <strong>${amount(group.amount_cents, row.currency)}</strong></summary>
            <ul>${group.items.map((item) => renderDebtItem(item, row.currency)).join("")}</ul>
          </details>`).join("")}
      </section>`;
  }

  function renderDebtItem(item, currency) {
    const context = [item.account, item.date ? formatDate(item.date) : "", item.estimated ? "Estimativa" : ""]
      .filter(Boolean).join(" · ");
    return `<li>
      <div class="net-worth-debt-item"><span>${escapeHtml(item.label)}${context ? `<small>${escapeHtml(context)}</small>` : ""}</span>
        <strong>${amount(item.amount_cents, currency)}</strong></div>
      ${item.invoices?.length ? `<ul class="net-worth-debt-invoices">${item.invoices.map((invoice) => `
        <li class="net-worth-debt-item"><span>${escapeHtml(formatMonthLabel(invoice.month))}</span>
          ${amount(invoice.amount_cents, currency)}</li>`).join("")}</ul>` : ""}
    </li>`;
  }

  function bindDebtDialog() {
    const trigger = body.querySelector("[data-net-worth-debt-open]");
    const dialog = body.querySelector("[data-net-worth-debt-dialog]");
    trigger.addEventListener("click", () => dialog.showModal());
    dialog.addEventListener("close", () => trigger.focus());
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  }

  function clearChart() {
    destroyChart(body.querySelector("[data-net-worth-chart]"));
  }

  function reset() {
    generation += 1;
    request = null;
    loadedAt = 0;
    clearChart();
    body.querySelector("[data-net-worth-debt-dialog]")?.close?.();
    body.replaceChildren();
    panel.setAttribute("aria-busy", "false");
  }

  return { show, reset };
}
