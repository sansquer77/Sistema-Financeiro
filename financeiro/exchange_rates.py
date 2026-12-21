from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote

from financeiro.accounts import cents_to_money, money_to_cents
from financeiro.database import get_connection
from financeiro.portfolio_quotes import QuoteCache, read_json_url
from financeiro.transactions import (
    PTAX_RATE_URL,
    TransactionError,
    convert_to_brl_cents,
    get_exchange_rate_to_brl,
    parse_exchange_rate,
    rate_to_micros,
)

USD_SALE_SERIES_URL = (
    "https://api.bcb.gov.br/dados/serie/bcdata.sgs.1/dados"
    "?formato=json&dataInicial={start}&dataFinal={end}"
)
_ptax_cache = QuoteCache(connection_factory=get_connection, read_json=read_json_url, error_type=TransactionError)


def _fetch_ptax_closes(currency: str, start: date, end: date) -> dict[str, int]:
    message = "Não foi possível consultar os boletins da PTAX no Banco Central."
    url = PTAX_RATE_URL.format(currency=quote(currency, safe=""), start=start.strftime("%m-%d-%Y"),
                              end=end.strftime("%m-%d-%Y"))
    try:
        payload = read_json_url(url, message, error_type=TransactionError)
        closing_rows = [row for row in payload.get("value", []) if row.get("tipoBoletim") == "Fechamento"]
        rates = {row["dataHoraCotacao"][:10]: rate_to_micros(parse_exchange_rate(row["cotacaoVenda"]))
                 for row in sorted(closing_rows, key=lambda row: row["dataHoraCotacao"])}
        if rates:
            return rates
    except (TransactionError, AttributeError, KeyError, TypeError, ValueError):
        if currency != "USD":
            raise TransactionError(message) from None
    if currency == "USD":
        usd_url = USD_SALE_SERIES_URL.format(start=start.strftime("%d/%m/%Y"), end=end.strftime("%d/%m/%Y"))
        payload = read_json_url(usd_url, message, error_type=TransactionError)
        try:
            rates = {datetime.strptime(row["data"], "%d/%m/%Y").date().isoformat():
                     rate_to_micros(parse_exchange_rate(row["valor"])) for row in payload}
            if rates:
                return rates
        except (KeyError, TypeError, ValueError):
            pass
    raise TransactionError(message)


def get_ptax_rates(currency: str, references: list[str], *, refresh: bool = False) -> dict[str, tuple[int, str]]:
    """Retorna a PTAX de fechamento publicada até cada referência, com a data efetiva."""
    # spec: patrimonio/patrimonio-liquido v1.5 — critério 4
    start = date.fromisoformat(min(references)) - timedelta(days=30)
    end = date.fromisoformat(max(references))
    rates = _ptax_cache.cached_loader(
        f"ptax:closing:{currency}", "PTAX indisponível.", 30 * 60,
        lambda: _fetch_ptax_closes(currency, start, end), force_refresh=refresh,
    )
    published = sorted(rates, reverse=True)
    result = {}
    for reference in references:
        quote_date = next((day for day in published if day <= reference), None)
        if quote_date:
            result[reference] = rates[quote_date], quote_date
    return result


def calculate_exchange_preview(
    source_currency: str,
    target_currency: str = "BRL",
    transaction_date: str | None = None,
    amount: object | None = None,
    transfer_rate: object | None = None,
) -> dict:
    """Calcula razão cambial e valor convertido com precisão decimal no domínio."""
    source = str(source_currency or "BRL").strip().upper()
    target = str(target_currency or "BRL").strip().upper()
    if str(transfer_rate or "").strip():
        rate = parse_exchange_rate(transfer_rate)
    else:
        source_to_brl = get_exchange_rate_to_brl(source, transaction_date)
        target_to_brl = get_exchange_rate_to_brl(target, transaction_date)
        rate = (source_to_brl / target_to_brl).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    result = {
        "source_currency": source,
        "target_currency": target,
        "date": transaction_date,
        "rate": f"{rate:.6f}",
    }
    if str(amount or "").strip():
        try:
            amount_cents = money_to_cents(amount)
        except Exception as exc:
            raise TransactionError("Valor invalido para a previa de cambio.") from exc
        destination_cents = convert_to_brl_cents(amount_cents, rate_to_micros(rate))
        result["destination_amount"] = cents_to_money(destination_cents)
    return result
