export function createTransactionForm({ state, elements, api }) {
  const {
    transactionForm, transactionType, transactionAccount, destinationAccount,
    destinationAmount, transferExchangeRate, exchangeRate, exchangeRateLabel,
    exchangeRateLabelText, transferExchangeRateLabelText,
  } = elements;

  destinationAccount.addEventListener("change", updateTransferExchangeRateState);
  transactionForm.elements.date.addEventListener("change", updateExchangeRateState);
  transactionForm.elements.date.addEventListener("change", updateTransferExchangeRateState);
  transactionForm.elements.amount.addEventListener("input", updateDestinationAmountFromRate);
  transferExchangeRate.addEventListener("input", updateDestinationAmountFromRate);

  async function updateExchangeRateState() {
    exchangeRateLabel.hidden = true;
    exchangeRate.type = "hidden";
    exchangeRate.disabled = false;
    exchangeRate.placeholder = "";
    exchangeRate.value = "1,000000";
    const account = state.accounts.find((entry) => String(entry.id) === transactionAccount.value);
    const dateValue = transactionForm.elements.date.value;
    if (transactionForm.elements.id.value || !account || account.currency === "BRL" || !dateValue) return;
    try {
      const preview = await exchangePreview(account.currency, "BRL", dateValue);
      exchangeRate.value = formatNumber(preview.rate, 6);
    } catch {
      exchangeRateLabelText.textContent = `Cotação (${account.currency} → BRL)`;
      exchangeRate.type = "text";
      exchangeRate.value = "";
      exchangeRate.placeholder = "Informe a cotação manualmente (ex.: 5,900000)";
      exchangeRateLabel.hidden = false;
    }
  }

  async function updateTransferExchangeRateState() {
    const source = state.accounts.find((entry) => String(entry.id) === transactionAccount.value);
    const destination = state.accounts.find((entry) => String(entry.id) === destinationAccount.value);
    updateTransferExchangeRateLabel(source, destination);
    if (transactionType.value !== "exchange" || transactionForm.elements.id.value) return;
    if (!source || !destination || source.currency === destination.currency || !transactionForm.elements.date.value) return;
    transferExchangeRate.placeholder = "Buscando cotação...";
    try {
      const preview = await exchangePreview(source.currency, destination.currency, transactionForm.elements.date.value, transactionForm.elements.amount.value);
      transferExchangeRate.value = formatNumber(conventionalRateFromInternal(preview.rate, source.currency, destination.currency), 6);
      setDestinationAmount(preview.destination_amount);
    } catch {
      transferExchangeRate.placeholder = "Ex.: 5,900000";
    }
  }

  async function updateDestinationAmountFromRate() {
    if (transactionType.value !== "exchange" || !transactionForm.elements.amount.value || !transferExchangeRate.value) return;
    const source = state.accounts.find((entry) => String(entry.id) === transactionAccount.value);
    const destination = state.accounts.find((entry) => String(entry.id) === destinationAccount.value);
    if (!source || !destination) return;
    const internalRate = internalRateFromConventional(transferExchangeRate.value, source.currency, destination.currency);
    if (!internalRate) return;
    try {
      const preview = await exchangePreview(source.currency, destination.currency, transactionForm.elements.date.value, transactionForm.elements.amount.value, internalRate);
      setDestinationAmount(preview.destination_amount);
    } catch {
      // Entradas parciais permanecem editáveis enquanto o usuário digita.
    }
  }

  function setDestinationAmount(value) {
    destinationAmount.value = formatNumber(value, 2);
  }

  async function exchangePreview(sourceCurrency, targetCurrency, dateValue, amount = "", transferRate = "") {
    const params = new URLSearchParams({ currency: sourceCurrency, target_currency: targetCurrency, date: dateValue });
    if (amount) params.set("amount", amount);
    if (transferRate) params.set("transfer_rate", transferRate);
    return api(`/api/exchange-rate?${params.toString()}`);
  }

  function updateTransferExchangeRateLabel(source, destination) {
    if (!transferExchangeRateLabelText) return;
    if (!source || !destination) {
      transferExchangeRateLabelText.textContent = "Cotação do câmbio";
      return;
    }
    const sourceCurrency = String(source.currency || "BRL").toUpperCase();
    const destinationCurrency = String(destination.currency || "BRL").toUpperCase();
    const hasBrlPair = sourceCurrency === "BRL" || destinationCurrency === "BRL";
    const baseCurrency = destinationCurrency === "BRL" ? sourceCurrency : destinationCurrency;
    const quoteCurrency = hasBrlPair ? "BRL" : sourceCurrency;
    transferExchangeRateLabelText.textContent = `Cotação (1 ${baseCurrency} = X ${quoteCurrency})`;
  }

  function parseRate(value) {
    const raw = String(value ?? "").trim();
    const normalized = raw.includes(",") ? raw.replace(/\./g, "").replace(",", ".") : raw;
    const rate = Number(normalized);
    return Number.isFinite(rate) && rate > 0 ? rate : null;
  }

  // spec: lancamentos/lancamentos v3.57 — critério 88
  // A cotação exibida usa a convenção "1 moeda estrangeira = X BRL" nos pares
  // com BRL, enquanto a API continua recebendo a razão interna origem -> destino.
  function conventionalRateFromInternal(value, sourceCurrency, destinationCurrency) {
    const rate = parseRate(value);
    return rate ? (shouldInvertRate(sourceCurrency, destinationCurrency) ? 1 / rate : rate) : null;
  }

  function internalRateFromConventional(value, sourceCurrency, destinationCurrency) {
    const rate = parseRate(value);
    return rate ? (shouldInvertRate(sourceCurrency, destinationCurrency) ? 1 / rate : rate) : null;
  }

  function transferExchangeRateForSubmission() {
    const source = state.accounts.find((entry) => String(entry.id) === transactionAccount.value);
    const destination = state.accounts.find((entry) => String(entry.id) === destinationAccount.value);
    const rate = internalRateFromConventional(
      transferExchangeRate.value,
      source?.currency,
      destination?.currency,
    );
    return rate ? formatNumber(rate, 6) : "";
  }

  function setTransferExchangeRateFromStored(value) {
    const source = state.accounts.find((entry) => String(entry.id) === transactionAccount.value);
    const destination = state.accounts.find((entry) => String(entry.id) === destinationAccount.value);
    const rate = conventionalRateFromInternal(value, source?.currency, destination?.currency);
    transferExchangeRate.value = rate ? formatNumber(rate, 6) : "";
  }

  function shouldInvertRate(sourceCurrency, destinationCurrency) {
    return String(destinationCurrency || "BRL").toUpperCase() !== "BRL";
  }

  function formatNumber(value, digits) {
    return Number(value || 0).toLocaleString("pt-BR", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  }

  return {
    updateExchangeRateState,
    updateTransferExchangeRateState,
    updateDestinationAmountFromRate,
    setTransferExchangeRateFromStored,
    transferExchangeRateForSubmission,
  };
}
