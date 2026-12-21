import test from "node:test";
import assert from "node:assert/strict";
import { createNetWorthView } from "../web/modules/net-worth-view.js";
import { formatDate, formatMonthLabel, formatMonthShortLabel } from "../web/modules/date-utils.js";
import { formatMoney } from "../web/modules/money-utils.js";

function mount(api, chart = null, selectors = {}) {
  const body = {
    innerHTML: "",
    querySelector: (selector) => selector === "[data-net-worth-chart]" ? chart : selectors[selector],
    replaceChildren() { this.innerHTML = ""; },
  };
  const refresh = { addEventListener(_type, handler) { this.click = handler; } };
  const panel = {
    querySelector: (selector) => selector === "[data-net-worth-content]" ? body : refresh,
    setAttribute(_name, value) { this.busy = value; },
  };
  const view = createNetWorthView({
    elements: { panel },
    services: { api },
    formatters: { formatDate, formatMonthLabel, formatMonthShortLabel, formatMoney, escapeHtml: String },
  });
  return { view, body, panel, refresh };
}

const empty = {
  has_data: false, totals_brl: null, by_currency: [], estimated: [], missing: [], missing_fx: [], history: [],
};

test("Patrimônio busca somente ao abrir e permite repetir uma consulta que falhou", async () => {
  const requests = [];
  const { view, body, panel, refresh } = mount(async (path) => {
    requests.push(path);
    if (requests.length === 1) throw new Error("offline");
    return empty;
  });
  assert.deepEqual(requests, []);
  const load = view.show();
  assert.equal(view.show(), load);
  assert.equal(panel.busy, "true");
  await load;
  assert.match(body.innerHTML, /Não foi possível carregar/);
  assert.equal(panel.busy, "false");
  await refresh.click();
  assert.deepEqual(requests, ["/api/cockpit/net-worth", "/api/cockpit/net-worth?refresh=1"]);
  assert.match(body.innerHTML, /Cadastre contas, investimentos ou dívidas/);
});

test("Patrimônio abre a composição, exibe os dois totais e devolve o foco", async () => {
  const trigger = {
    addEventListener(type, fn) { this[type] = fn; },
    focus() { this.focused = true; },
  };
  const dialog = {
    addEventListener(type, fn) { this[type === "close" ? "onClose" : type] = fn; },
    showModal() { this.open = true; },
    close() { this.open = false; this.onClose?.(); },
  };
  const { view, body } = mount(async () => ({
    ...empty, has_data: true, as_of: "2026-12-21", totals_brl: { debts: 18000 },
    cockpit_installments_by_currency: { BRL: 7200 },
    debt_breakdown: [{ currency: "BRL", amount_cents: 18000, groups: [{
      kind: "card_invoices", amount_cents: 18000, items: [{ label: "Cartão", amount_cents: 18000,
        invoices: [{ month: "2026-12", amount_cents: 18000 }] }],
    }] }],
  }), null, { "[data-net-worth-debt-open]": trigger, "[data-net-worth-debt-dialog]": dialog });
  await view.show();
  assert.match(body.innerHTML, /Composição dos passivos/);
  assert.match(body.innerHTML, /R\$\s*180,00/);
  assert.match(body.innerHTML, /Parcelas em aberto na Situação/);
  assert.match(body.innerHTML, /R\$\s*72,00/);
  assert.match(body.innerHTML, /dezembro de 2026/);
  trigger.click();
  assert.equal(dialog.open, true);
  dialog.click({ target: dialog });
  assert.equal(dialog.open, false);
  assert.equal(trigger.focused, true);
});

test("Patrimônio descarta resposta de uma sessão anterior", async () => {
  let resolvePrevious;
  const { view, body, panel } = mount(() => new Promise((resolve) => { resolvePrevious = resolve; }));
  const previous = view.show();
  view.reset();
  resolvePrevious(empty);
  await previous;
  assert.equal(body.innerHTML, "");
  assert.equal(panel.busy, "false");
});

test("Patrimônio preserva lacunas na série e formata saldos na moeda original", async () => {
  globalThis.document = { documentElement: {} };
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
  let drawnValues;
  globalThis.ApexCharts = class {
    constructor(_element, options) { drawnValues = options.series[0].data; }
    render() { return Promise.resolve(); }
    destroy() {}
  };
  const chart = { isConnected: true, closest: () => null, replaceChildren() {} };
  const { view, body } = mount(async () => ({
    ...empty, has_data: true, as_of: "2026-12-21", missing_fx: ["USD"],
    by_currency: [{ currency: "USD", cash: 10000, investments: 0, debts: 1000, net_worth: 9000, fx_micros: null }],
    history: [
      { month: "2026-09", as_of: null, net_worth_cents: null, source: "before_coverage" },
      { month: "2026-10", as_of: "2026-10-31", net_worth_cents: 0, source: "reconstructed" },
      { month: "2026-11", as_of: null, net_worth_cents: null, source: "missing" },
    ],
  }), chart);
  await view.show();
  assert.deepEqual(drawnValues, [0, null]);
  assert.match(body.innerHTML, /PTAX indisponível para USD/);
  assert.match(body.innerHTML, /US\$\s*90,00/);
  assert.match(body.innerHTML, /Sem dados suficientes/);
  assert.match(body.innerHTML, /Antes do acompanhamento/);
  assert.match(body.innerHTML, /desde outubro de 2026/);
  assert.match(body.innerHTML, /money-value/);
  view.reset();
});
