"""Financial net worth in native currencies and BRL."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from financeiro.calendar_rules import month_end_date, shift_month
from financeiro.database import get_connection
from financeiro.exchange_rates import get_ptax_rates
from financeiro.loans import estimate_remaining_price_values
from financeiro.open_debts import get_open_debts
from financeiro.portfolio import assemble_portfolio_positions, build_unquoted_portfolio_positions, decimal_to_micros_value
from financeiro.portfolio_positions import load_position_inputs
from financeiro.transactions import TransactionError, convert_to_brl_cents

COMPONENTS = ("cash", "investments", "debts")
CALCULATION_VERSION = 3


def _day(value):
    return value[:10] if value else ""


def _active(row, as_of):
    return not row["archived_at"] or _day(row["archived_at"]) > as_of


def _installment(row):
    return row["series_kind"] == "installment" or bool(row["installment_index"] and row["installment_count"])


def _series_starts(rows):
    starts = {}
    for row in rows:
        if row["series_id"] and _installment(row):
            key = row["series_id"]
            starts[key] = min(starts.get(key, row["date"]), row["date"])
    return starts


def _ledger(conn, user_id):
    tables = (
        "checking_accounts", "transactions", "credit_cards", "credit_card_transactions",
        "credit_card_payments", "loans", "loan_payment_links", "revolving_loans",
        "revolving_loan_payment_links", "revolving_loan_terms_history",
    )
    schema = {}
    # spec: patrimonio/patrimonio-liquido v1.4 — critério 12
    for name in tables:
        active_movements = " AND archived_at IS NULL" if name in {"transactions", "credit_card_transactions"} else ""
        schema[name] = [dict(row) for row in conn.execute(
            f"SELECT * FROM {name} WHERE user_id=?{active_movements}", (user_id,),
        )]
    schema["account_series"] = _series_starts(schema["transactions"])
    schema["card_series"] = _series_starts(schema["credit_card_transactions"])
    schema["loan_payments"] = defaultdict(list)
    transactions = {row["id"]: row for row in schema["transactions"]}
    for link in schema["loan_payment_links"]:
        row = transactions.get(link["transaction_id"])
        if link["valid"] and link["recognized"] and row and row["reconciled_at"]:
            schema["loan_payments"][link["loan_id"]].append((row, link["contractual_amount_cents"]))
    schema["revolving_terms"] = defaultdict(list)
    for term in sorted(schema["revolving_loan_terms_history"], key=lambda item: (item["effective_date"], item["id"])):
        schema["revolving_terms"][term["revolving_loan_id"]].append(term)
    return schema


def _add(buckets, currency, field, cents):
    if cents:
        buckets[currency][field] += int(cents)


def _add_debt(buckets, details, currency, kind, label, cents, **metadata):
    # spec: patrimonio/patrimonio-liquido v1.4 — critério 14
    if cents <= 0:
        return
    _add(buckets, currency, "debts", cents)
    if details is not None:
        details[currency][kind].append({"label": label, "amount_cents": cents, **metadata})


def _loan_start(loan, payments):
    dates = [_day(loan["created_at"]), loan["principal_balance_date"], *(row["date"] for row, _ in payments)]
    return min(day for day in dates if day)


def _coverage_start(data, as_of):
    # spec: patrimonio/patrimonio-liquido v1.4 — critério 11
    accounts = data["checking_accounts"]
    cash_dates = [row["date"] for row in data["transactions"] if row["date"] <= as_of]
    cash_dates.extend(_day(row["created_at"]) for row in accounts if row["initial_balance_cents"])
    if cash_dates:
        return min(cash_dates)
    if accounts:
        return min(_day(row["created_at"]) for row in accounts)
    return min((_day(row["created_at"]) for row in data["credit_cards"] + data["loans"] + data["revolving_loans"]),
               default=as_of)


def _cash_and_installments(data, as_of, buckets, historical, details=None):
    # spec: patrimonio/patrimonio-liquido v1.4 — critérios 1 e 3
    accounts = {a["id"]: a for a in data["checking_accounts"] if _active(a, as_of)}
    payments = {p["transaction_id"] for p in data["credit_card_payments"] if p["payment_date"] <= as_of}
    loan_ids = {loan["id"] for loan in data["loans"] if _active(loan, as_of)
                and _loan_start(loan, data["loan_payments"][loan["id"]]) <= as_of}
    revolving_ids = {loan["id"] for loan in data["revolving_loans"] if loan["status"] == "active"}
    contract_links = {p["transaction_id"] for p in data["loan_payment_links"]
                      if p["valid"] and p["loan_id"] in loan_ids and (historical or _day(p["linked_at"]) <= as_of)}
    links = contract_links | {p["transaction_id"] for p in data["revolving_loan_payment_links"]
                             if p["valid"] and p["revolving_loan_id"] in revolving_ids and _day(p["linked_at"]) <= as_of}
    linked_series = {row["series_id"] for row in data["transactions"]
                     if row["series_id"] and row["id"] in contract_links and _installment(row)}
    balances = {a["id"]: a["initial_balance_cents"] for a in accounts.values() if _day(a["created_at"]) <= as_of}
    for row in data["transactions"]:
        source_id, destination_id = row["account_id"], row["destination_account_id"]
        if row["date"] <= as_of:
            for account_id in (source_id, destination_id):
                if account_id in accounts:
                    balances.setdefault(account_id, accounts[account_id]["initial_balance_cents"])
        reconciled = bool(row["reconciled_at"] and (historical or _day(row["reconciled_at"]) <= as_of))
        installment = row["type"] == "expense" and _installment(row)
        linked = row["id"] in links or (installment and row["series_id"] in linked_series)
        requires_settlement = installment or linked
        posted = row["date"] <= as_of and (not requires_settlement or reconciled or row["id"] in payments)
        if posted:
            if source_id in accounts:
                balances[source_id] += row["amount_cents"] if row["type"] == "income" else -row["amount_cents"]
            if row["type"] == "transfer" and destination_id in accounts:
                balances[destination_id] += row["destination_amount_cents"] or row["amount_cents"]
        elif (source_id in accounts and installment and not linked and row["id"] not in payments
              and data["account_series"].get(row["series_id"], row["date"]) <= as_of):
            account = accounts[source_id]
            _add_debt(buckets, details, account["currency"], "installments", row["description"], row["amount_cents"],
                      account=account["name"], date=row["date"])
    negative = defaultdict(int)
    for account_id, balance in balances.items():
        currency = accounts[account_id]["currency"]
        buckets[currency]
        _add(buckets, currency, "cash", max(0, balance))
        amount = max(0, -balance)
        negative[currency] += amount
        _add_debt(buckets, details, currency, "negative_balances", accounts[account_id]["name"], amount)
    return negative


def _card_debt(data, as_of, buckets, details=None):
    # spec: patrimonio/patrimonio-liquido v1.4 — critério 2
    cards = {c["id"]: c for c in data["credit_cards"]}
    settled = {(p["credit_card_id"], p["invoice_month"]) for p in data["credit_card_payments"]
               if p["payment_date"] <= as_of}
    totals = defaultdict(int)
    invoices = defaultdict(lambda: defaultdict(int))
    residual_ids = set()
    for row in data["credit_card_transactions"]:
        key = (row["credit_card_id"], row["invoice_month"])
        incurred = data["card_series"].get(row["series_id"], row["date"]) if _installment(row) else row["date"]
        if key[0] not in cards or key in settled or incurred > as_of:
            continue
        amount = row["amount_cents"] if row["type"] == "expense" else -row["amount_cents"]
        totals[key[0]] += amount
        if details is not None:
            invoices[key[0]][key[1]] += amount
        if row["type"] == "expense":
            residual_ids.add((key[0], row["id"]))
    for card_id, amount in totals.items():
        card = cards[card_id]
        months = [{"month": month, "amount_cents": cents} for month, cents in sorted(invoices[card_id].items()) if cents]
        _add_debt(buckets, details, card["currency"], "card_invoices", card["name"], amount, invoices=months)
    return residual_ids, totals


def _contract_debt(data, as_of, historical, buckets, negative, card_items, card_totals, details=None):
    # spec: patrimonio/patrimonio-liquido v1.4 — critérios 2, 3 e 5
    estimated, missing = set(), set()
    for loan in data["loans"]:
        payments = data["loan_payments"][loan["id"]]
        if not _active(loan, as_of) or _loan_start(loan, payments) > as_of:
            continue
        latest_payment = max((row["date"] for row, _ in payments if row["date"] <= as_of),
                             default="")
        principal = loan["principal_balance_cents"]
        principal_date = loan["principal_balance_date"] or ""
        estimated_principal = principal is None or not principal_date or principal_date > as_of or latest_payment >= principal_date
        if estimated_principal:
            later = sorted(((row, contractual) for row, contractual in payments
                            if historical and row["date"] > as_of),
                           key=lambda payment: payment[0]["date"])
            installment = loan["installment_cents"]
            monthly_rate = loan["monthly_rate_micros"]
            sac = loan["amortization_system"] == "sac"
            # spec: patrimonio/patrimonio-liquido v1.4 — critério 5
            # Uma referência ausente impede separar o desembolso histórico SAC dos juros de atraso.
            if sac and any(contractual is None for _, contractual in later):
                monthly_rate = None
            commitment = loan["remaining_commitment_cents"] + sum(
                min(row["amount_cents"], contractual or (row["amount_cents"] if sac else installment))
                for row, contractual in later
            )
            if later and later[0][1]:
                installment = later[0][1]
            principal, _ = estimate_remaining_price_values(
                installment, loan["remaining_installments"] + len(later), monthly_rate,
                commitment, loan["amortization_system"],
            )
            if principal is None:
                principal = commitment
            if principal:
                estimated.add("debts")
        _add_debt(buckets, details, loan["currency"], "loans", loan["name"], principal,
                  estimated=estimated_principal)
    overdraft = defaultdict(int)
    for loan in data["revolving_loans"]:
        closed = loan["status"] != "active"
        if closed and (not historical or _day(loan["updated_at"]) <= as_of):
            continue
        balance = loan["balance_cents"]
        if historical:
            term = next((term for term in reversed(data["revolving_terms"][loan["id"]])
                         if term["effective_date"] <= as_of), None)
            if term:
                balance = term["balance_cents"]
            elif loan["balance_date"] > as_of:
                continue
        elif loan["balance_date"] > as_of:
            missing.add("debts")
            continue
        if loan["debt_type"] == "overdraft":
            overdraft[loan["currency"]] += balance
        elif (loan["source_card_id"], loan["source_residual_transaction_id"]) not in card_items:
            overlap = max(0, card_totals.get(loan["source_card_id"], 0))
            _add_debt(buckets, details, loan["currency"], "revolving", loan["name"], balance - overlap,
                      estimated=bool(overlap))
            if overlap and balance:
                estimated.add("card_overlap")
    for currency, amount in overdraft.items():
        _add_debt(buckets, details, currency, "overdrafts", "Cheque especial registrado", amount - negative[currency],
                  estimated=bool(amount and negative[currency]))
        if amount and negative[currency]:
            estimated.add("overdraft")
    return estimated, missing


def _components(data, as_of, investments, *, historical=False, debt_details=None):
    buckets = defaultdict(lambda: dict.fromkeys(COMPONENTS, 0))
    negative = _cash_and_installments(data, as_of, buckets, historical, debt_details)
    card_items, card_totals = _card_debt(data, as_of, buckets, debt_details)
    estimated, missing = _contract_debt(data, as_of, historical, buckets, negative, card_items, card_totals, debt_details)
    for row in investments:
        _add(buckets, row["currency"], "investments", row["value"])
        if row["estimated"]:
            estimated.add("investments")
    return buckets, estimated, missing


def _asset_key(row):
    return (row["account_id"], row["currency"], row["asset_type"], row["asset_identifier"] or "", row["asset_name"] or "")


def _historical_investments(inputs, snapshots, reference):
    # spec: patrimonio/patrimonio-liquido v1.4 — critério 8
    holdings = defaultdict(lambda: {"quantity": 0, "cost": 0})
    for row in build_unquoted_portfolio_positions(inputs):
        holding = holdings[_asset_key(row)]
        holding["quantity"] += decimal_to_micros_value(row["quantity"])
        holding["cost"] += row["total_cost_cents"]
    by_asset = {_asset_key(row): row for row in snapshots if row["as_of_date"] <= reference}
    result = []
    for key, holding in holdings.items():
        snapshot = by_asset.get(key)
        compatible = (snapshot and snapshot["quantity_micros"] == holding["quantity"]
                      and snapshot["cost_basis_cents"] == holding["cost"])
        result.append({
            "currency": key[1],
            "value": snapshot["market_value_cents"] if compatible else holding["cost"],
            "estimated": not compatible or snapshot["valuation_status"] != "observed" or snapshot["as_of_date"] < reference,
        })
    return result


def _read_rates(currency, references, refresh):
    try:
        return {(currency, day): rate for day, rate in get_ptax_rates(currency, references, refresh=refresh).items()}
    except (TransactionError, OSError, ValueError, TypeError):
        return {}


def _public_position(as_of, buckets, estimated, missing, rates):
    totals = dict.fromkeys(COMPONENTS, 0)
    rows = []
    missing_fx = []
    for currency, amounts in sorted(buckets.items(), key=lambda pair: (pair[0] != "BRL", pair[0])):
        rate, fx_date = (1_000_000, None) if currency == "BRL" else rates.get((currency, as_of), (None, None))
        native = amounts["cash"] + amounts["investments"] - amounts["debts"]
        converted = {key: convert_to_brl_cents(amount, rate) for key, amount in amounts.items()} if rate else None
        if converted:
            for key, amount in converted.items():
                totals[key] += amount
        elif any(amounts.values()):
            missing_fx.append(currency)
        rows.append({"currency": currency, **amounts, "net_worth": native, "fx_micros": rate, "fx_date": fx_date,
                     "debts_brl": converted["debts"] if converted else (None if amounts["debts"] else 0),
                     "net_worth_brl": (converted["cash"] + converted["investments"] - converted["debts"])
                     if converted else (None if any(amounts.values()) else 0)})
    complete = not missing_fx and not missing
    aggregate = {**totals, "net_worth": totals["cash"] + totals["investments"] - totals["debts"]}
    return {
        "as_of": as_of, "by_currency": rows, "estimated": sorted(estimated),
        "missing": sorted(missing), "missing_fx": missing_fx,
        "totals_brl": aggregate if complete else None,
        "subtotal_brl": aggregate if not complete and any(row["fx_micros"] for row in rows) else None,
    }


def _save_history(user_id, captured_at, points):
    if not points:
        return
    # spec: patrimonio/patrimonio-liquido v1.4 — critérios 9 e 13
    with get_connection() as conn:
        conn.executemany(
            """INSERT INTO net_worth_monthly_snapshots
                   (user_id, month, as_of, captured_at, net_worth_cents, estimated, source, calculation_version)
               VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(user_id, month) DO UPDATE SET
                   as_of=excluded.as_of, captured_at=excluded.captured_at, source=excluded.source,
                   net_worth_cents=excluded.net_worth_cents, estimated=excluded.estimated,
                   calculation_version=excluded.calculation_version
               WHERE (excluded.source = net_worth_monthly_snapshots.source
                      AND (excluded.as_of, excluded.captured_at) >=
                          (net_worth_monthly_snapshots.as_of, net_worth_monthly_snapshots.captured_at))
                  OR (excluded.source = 'reconstructed' AND net_worth_monthly_snapshots.source = 'reconstructed'
                      AND excluded.calculation_version > net_worth_monthly_snapshots.calculation_version)
                  OR (excluded.source = 'snapshot' AND net_worth_monthly_snapshots.source = 'reconstructed')""",
            [(user_id, point["month"], point["as_of"], captured_at, point["net_worth_cents"], point["estimated"],
              "snapshot" if point["source"] == "current" else point["source"], CALCULATION_VERSION) for point in points],
        )


def get_net_worth(user_id: int, *, today: date | None = None, refresh: bool = False) -> dict:
    today = today or date.today()
    captured_at = datetime.now(timezone.utc).isoformat()
    current_month, as_of = today.strftime("%Y-%m"), today.isoformat()
    months = [shift_month(current_month, -offset) for offset in range(11, -1, -1)]
    references = {month: month_end_date(month) for month in months[:-1]} | {current_month: as_of}
    with get_connection() as conn:
        conn.execute("BEGIN")
        data = _ledger(conn, user_id)
        cockpit_installments = get_open_debts(user_id, today=today, connection=conn)["by_currency_cents"]
        position_inputs = load_position_inputs(conn, user_id)
        first_activity = _coverage_start(data, as_of)
        saved = {row["month"]: dict(row) for row in conn.execute(
            """SELECT * FROM net_worth_monthly_snapshots WHERE user_id=? AND month>=?
               AND (source='snapshot' OR calculation_version=?)""",
            (user_id, max(months[0], first_activity[:7]), CALCULATION_VERSION),
        )}
        historical_inputs = {}
        for month in months[:-1]:
            reference = references[month]
            if reference < first_activity or (month in saved and (not refresh or saved[month]["source"] == "snapshot")):
                continue
            snapshots = conn.execute(
                "SELECT * FROM investment_monthly_snapshots WHERE user_id=? AND snapshot_month=?", (user_id, month),
            ).fetchall()
            historical_inputs[month] = (load_position_inputs(conn, user_id, as_of=reference), snapshots)
    positions = assemble_portfolio_positions({
        **position_inputs,
        **{key: [row for row in position_inputs[key] if row["date"] <= as_of] for key in ("operations", "openings")},
    }, user_id)
    current_investments = [
        {"currency": p["currency"], "value": p["current_value_cents"],
         "estimated": p.get("quote_status") != "ok" or not p.get("quote_date")}
        for p in positions
    ]
    debt_details = defaultdict(lambda: defaultdict(list))
    models = {current_month: (as_of, *_components(data, as_of, current_investments, debt_details=debt_details))}
    for month, (inputs, snapshots) in historical_inputs.items():
        reference = references[month]
        investments = _historical_investments(inputs, snapshots, reference)
        models[month] = (reference, *_components(data, reference, investments, historical=True))
    currencies = sorted({currency for _, buckets, _, _ in models.values() for currency, amounts in buckets.items()
                         if currency != "BRL" and any(amounts.values())})
    rates = {}
    if currencies:
        with ThreadPoolExecutor(max_workers=min(4, len(currencies))) as executor:
            for items in executor.map(lambda currency: _read_rates(currency, list(references.values()), refresh), currencies):
                rates.update(items)
    result = _public_position(*models[current_month], rates)
    debt_breakdown = [
        {"currency": row["currency"], "amount_cents": row["debts"], "amount_brl_cents": row["debts_brl"],
         "groups": [{"kind": kind, "amount_cents": sum(item["amount_cents"] for item in items), "items": items}
                    for kind, items in debt_details[row["currency"]].items()]}
        for row in result["by_currency"] if row["debts"]
    ]
    history = []
    captures = []
    for month in months:
        current = month == current_month
        position = result if current else _public_position(*models[month], rates) if month in models else None
        available = position["totals_brl"] if position and (not current or position["by_currency"]) else None
        if available is None and not current and month in saved:
            row = saved[month]
            history.append({"month": month, "as_of": row["as_of"], "net_worth_cents": row["net_worth_cents"],
                            "source": row["source"], "estimated": bool(row["estimated"])})
            continue
        subtotal = position["subtotal_brl"] if position else None
        source = "current" if current else "reconstructed"
        if available is None:
            source = "before_coverage" if references[month] < first_activity else "missing"
        point = {
            "month": month, "as_of": position["as_of"] if position else None,
            "net_worth_cents": available["net_worth"] if available else None,
            "partial_net_worth_cents": subtotal["net_worth"] if subtotal else None,
            "source": source,
            "estimated": bool(position and position["estimated"]),
        }
        history.append(point)
        if available:
            captures.append(point)
    _save_history(user_id, captured_at, captures)
    return {**result, "history": history, "has_data": bool(result["by_currency"] or result["missing"]),
            "debt_breakdown": debt_breakdown, "cockpit_installments_by_currency": cockpit_installments}
