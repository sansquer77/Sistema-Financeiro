from __future__ import annotations

from http import HTTPStatus

from financeiro.accounts import cents_to_money, recompute_account_balance
from financeiro.calendar_rules import shift_month
from financeiro.revolving_loans import get_revisable_card_revolving, revise_card_revolving_balance
from financeiro.transactions import convert_to_brl_cents


class CreditCardError(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        self.message = message
        self.status = status
        super().__init__(message)


def invoice_balance_cents(conn, user_id: int, card_id: int, invoice_month: str) -> int:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(CASE type WHEN 'expense' THEN amount_cents
                   WHEN 'income' THEN -amount_cents ELSE 0 END), 0) AS total
        FROM credit_card_transactions
        WHERE user_id = ? AND credit_card_id = ? AND invoice_month = ? AND archived_at IS NULL
        """,
        (user_id, card_id, invoice_month),
    ).fetchone()
    return int(row["total"])


def invoice_payment_status(conn, user_id: int, card_id: int, invoice_month: str):
    return conn.execute(
        """SELECT reopened_at FROM credit_card_payments
           WHERE user_id = ? AND credit_card_id = ? AND invoice_month = ?""",
        (user_id, card_id, invoice_month),
    ).fetchone()


def is_invoice_paid(conn, user_id: int, card_id: int, invoice_month: str) -> bool:
    return invoice_payment_status(conn, user_id, card_id, invoice_month) is not None


def is_invoice_closed(conn, user_id: int, card_id: int, invoice_month: str) -> bool:
    payment = invoice_payment_status(conn, user_id, card_id, invoice_month)
    return payment is not None and payment["reopened_at"] is None


def ensure_no_pending_residual_revision(conn, user_id: int, card_id: int) -> None:
    source = conn.execute(
        """SELECT invoice_month FROM credit_card_payments
           WHERE user_id=? AND credit_card_id=? AND reopened_at IS NOT NULL
             AND residual_transaction_id IS NOT NULL""",
        (user_id, card_id),
    ).fetchone()
    if source:
        raise CreditCardError(f"Salve primeiro a revisão da fatura {source['invoice_month']}.", HTTPStatus.CONFLICT)


def _partial_revision(conn, payment, total: int):
    # spec: cartoes/cartoes v2.33 — critérios de reabertura 5 a 7
    user_id, card_id = payment["user_id"], payment["credit_card_id"]
    month, payment_date = payment["invoice_month"], payment["payment_date"]
    residual_id = payment["residual_transaction_id"]
    if residual_id is None and (payment["reopened_at"] or total <= payment["amount_cents"]):
        return None
    remainder = total - payment["amount_cents"]
    if residual_id is None:
        # O rotativo ativo precisa apontar para o lançamento original do mesmo
        # pagamento. Descrição e valor isolados não identificam um legado.
        residual = conn.execute(
            """SELECT t.* FROM revolving_loans r
               JOIN credit_card_transactions t ON t.id=r.source_residual_transaction_id
                    AND t.user_id=r.user_id AND t.credit_card_id=r.source_card_id
               WHERE r.user_id=? AND r.source_card_id=? AND r.status='active'
                 AND t.description=? AND t.date=? AND t.amount_cents=?""",
            (user_id, card_id, f"Saldo da fatura {month[5:7]}/{month[:4]}", payment_date, remainder),
        ).fetchone()
    else:
        residual = conn.execute(
            """SELECT * FROM credit_card_transactions
               WHERE id=? AND user_id=? AND credit_card_id=?""",
            (residual_id, user_id, card_id),
        ).fetchone()
    if (not residual or residual["archived_at"] or residual["type"] != "expense"
            or residual["invoice_month"] <= month or residual["date"] != payment_date):
        raise CreditCardError("O saldo transferido desta fatura não pôde ser confirmado para revisão.", HTTPStatus.CONFLICT)
    if is_invoice_paid(conn, user_id, card_id, residual["invoice_month"]):
        raise CreditCardError("A fatura que recebeu o saldo já tem pagamento registrado.", HTTPStatus.CONFLICT)
    loan = get_revisable_card_revolving(conn, user_id, card_id, residual, payment_date)
    if loan is None or (not payment["reopened_at"] and residual["amount_cents"] != remainder):
        raise CreditCardError("O saldo do rotativo já foi alterado. Confira o histórico antes de revisar.", HTTPStatus.CONFLICT)
    if remainder < 0:
        raise CreditCardError("O total revisado ficou abaixo do valor pago. É preciso conferir o crédito com o cartão.")
    preview = {
        "transaction_id": residual["id"],
        "invoice_month": residual["invoice_month"],
        "previous_amount": cents_to_money(residual["amount_cents"]),
        "revised_amount": cents_to_money(remainder),
        "difference": cents_to_money(remainder - residual["amount_cents"]),
    }
    return residual, loan, remainder, preview


def describe_invoice_payment(conn, payment, currency: str, total: int) -> dict:
    details = dict(payment, can_reopen=False)
    try:
        partial = _partial_revision(conn, payment, total)
    except CreditCardError as exc:
        details["revision_blocked_reason"] = exc.message
    else:
        details["can_reopen"] = not payment["reopened_at"] and (partial is not None or total == payment["amount_cents"])
        if partial and payment["reopened_at"]:
            details["residual_revision"] = partial[3]
    return format_card_payment(details, currency)


def revise_invoice_payment(conn, user_id: int, card, month: str, *, reopen: bool,
                           confirmed_revision: dict | None = None) -> dict:
    # spec: cartoes/cartoes v2.33 — critérios de reabertura 1 a 7
    # O vínculo permanece ativo para as consultas financeiras durante a revisão.
    payment = conn.execute(
        """SELECT p.*, a.name AS account_name, t.amount_cents AS debit_cents,
                  t.exchange_rate_micros AS debit_exchange_rate
           FROM credit_card_payments p
           JOIN checking_accounts a ON a.id = p.account_id AND a.user_id = p.user_id
           LEFT JOIN transactions t ON t.id = p.transaction_id AND t.user_id = p.user_id
               AND t.account_id = p.account_id AND t.type = 'expense'
               AND t.date = p.payment_date AND t.archived_at IS NULL
           WHERE p.user_id = ? AND p.credit_card_id = ? AND p.invoice_month = ?""",
        (user_id, card["id"], month),
    ).fetchone()
    if payment is None:
        raise CreditCardError("Esta fatura não tem pagamento registrado.", HTTPStatus.CONFLICT)
    if bool(payment["reopened_at"]) == reopen:
        raise CreditCardError("Esta fatura já está reaberta." if reopen else "Esta fatura não está reaberta.",
                              HTTPStatus.CONFLICT)
    if payment["debit_cents"] != payment["amount_cents"]:
        raise CreditCardError("O débito vinculado foi alterado. Confira o lançamento na conta.", HTTPStatus.CONFLICT)
    total = invoice_balance_cents(conn, user_id, card["id"], month)
    partial = _partial_revision(conn, payment, total)
    if reopen and partial is None and total != payment["amount_cents"]:
        raise CreditCardError("Confira o total da fatura e o débito vinculado antes de reabrir.", HTTPStatus.CONFLICT)
    if not reopen and total <= 0:
        raise CreditCardError("O total revisado da fatura deve ser maior que zero.")

    residual_id = payment["residual_transaction_id"]
    paid_cents = payment["amount_cents"] if partial else total
    applied_revision = None
    if partial:
        residual, loan, remainder, preview = partial
        residual_id = residual["id"]
        if not reopen:
            if confirmed_revision != preview:
                raise CreditCardError("Confira e confirme novamente a prévia do saldo transferido.", HTTPStatus.CONFLICT)
            if remainder != residual["amount_cents"]:
                conn.execute(
                    """UPDATE credit_card_transactions SET
                           amount_cents=CASE WHEN ?>0 THEN ? ELSE amount_cents END,
                           amount_brl_cents=CASE WHEN ?>0 THEN ? ELSE amount_brl_cents END,
                           archived_at=CASE WHEN ?=0 THEN CURRENT_TIMESTAMP ELSE NULL END,
                           reconciled_at=NULL, updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?""",
                    (remainder, remainder, remainder, convert_to_brl_cents(remainder, residual["exchange_rate_micros"]),
                     remainder, residual_id, user_id),
                )
                revise_card_revolving_balance(conn, loan, remainder)
            applied_revision = preview
    elif not reopen and total != payment["amount_cents"]:
        conn.execute(
            """UPDATE transactions SET amount_cents = ?, amount_brl_cents = ?, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND user_id = ?""",
            (total, convert_to_brl_cents(total, payment["debit_exchange_rate"]), payment["transaction_id"], user_id),
        )
        recompute_account_balance(conn, user_id, payment["account_id"])
    updated = conn.execute(
        """UPDATE credit_card_payments
           SET amount_cents = ?, residual_transaction_id = ?,
               reopened_at = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE NULL END
           WHERE id = ? AND user_id = ?
           RETURNING *""",
        (paid_cents, residual_id, reopen, payment["id"], user_id),
    ).fetchone()
    result = describe_invoice_payment(conn, dict(updated, account_name=payment["account_name"]), card["currency"], total)
    if applied_revision:
        result["applied_residual_revision"] = applied_revision
    return result


def load_invoice_history(conn, user_id: int, card_id: int, month: str) -> list[dict]:
    months = [shift_month(month, offset) for offset in range(-2, 3)]
    rows = conn.execute(
        """
        SELECT
            invoice_month,
            SUM(CASE WHEN type = 'expense' THEN amount_cents ELSE -amount_cents END) AS total_cents
        FROM credit_card_transactions
        WHERE user_id = ?
            AND credit_card_id = ?
            AND invoice_month BETWEEN ? AND ?
            AND archived_at IS NULL
        GROUP BY invoice_month
        """,
        (user_id, card_id, months[0], months[-1]),
    ).fetchall()
    totals = {row["invoice_month"]: int(row["total_cents"] or 0) for row in rows}
    return [
        {
            "month": invoice_month,
            "amount": cents_to_money(totals.get(invoice_month, 0)),
            "amount_cents": totals.get(invoice_month, 0),
        }
        for invoice_month in months
    ]


def format_card_payment(payment: dict, currency: str) -> dict:
    payment["amount"] = cents_to_money(payment.pop("amount_cents"))
    payment["card_currency"] = currency
    return payment
