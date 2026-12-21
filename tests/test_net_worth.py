from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from app import AppHandler
from financeiro import database
from financeiro.http_routes import resolve_route
from financeiro.net_worth import get_net_worth
from financeiro.transactions import TransactionError


class NetWorthTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(database, "DATA_DIR", Path(tmp)))
        self.enterContext(patch.object(database, "DB_PATH", Path(tmp) / "finance.db"))
        database.initialize_database()
        with database.get_connection() as conn:
            conn.execute("INSERT INTO users(id, name, email, password_hash) VALUES(1, 'Ana', 'a@example.com', 'test')")
            conn.execute("INSERT INTO users(id, name, email, password_hash) VALUES(2, 'Bia', 'b@example.com', 'test')")
        self.today = date(2026, 12, 21)

    def account(self, conn, amount, currency="BRL", user_id=1):
        return conn.execute(
            """INSERT INTO checking_accounts(user_id, name, bank_name, currency, initial_balance_cents, created_at)
               VALUES (?, 'Conta', 'Banco', ?, ?, '2026-10-01') RETURNING id""",
            (user_id, currency, amount),
        ).fetchone()[0]

    def test_deduplicates_cards_rotative_bank_overdraft_and_contract_installments(self):
        with database.get_connection() as conn:
            bank_id = self.account(conn, 100000)
            self.account(conn, -5000)
            card_id = conn.execute(
                """INSERT INTO credit_cards(user_id,name,issuer,currency,closing_day,due_day,limit_cents)
                   VALUES(1,'Cartão','Banco','BRL',25,10,50000) RETURNING id"""
            ).fetchone()[0]
            conn.executemany(
                """INSERT INTO credit_card_transactions(id,user_id,credit_card_id,type,description,amount_cents,date,invoice_month)
                   VALUES(?,1,?,?,?,?,?,?)""",
                [
                    (11, card_id, "expense", "Original", 10000, "2026-10-01", "2026-10"),
                    (12, card_id, "expense", "Residual", 6000, "2026-10-20", "2026-11"),
                    (13, card_id, "expense", "Juros cobrados", 1000, "2026-11-01", "2026-11"),
                    (14, card_id, "income", "Estorno", 500, "2026-11-01", "2026-11"),
                    (15, card_id, "expense", "Compra futura", 999, "2026-12-22", "2027-01"),
                ],
            )
            conn.executemany(
                """INSERT INTO transactions(id,user_id,account_id,type,description,amount_cents,date,series_kind,series_id)
                   VALUES(?,1,?,'expense','Débito',?,?,?,?)""",
                [(41, bank_id, 4000, "2026-10-20", "single", None),
                 (42, bank_id, 5000, "2026-12-01", "installment", "loan"),
                 (43, bank_id, 5000, "2027-01-01", "installment", "loan"),
                 (44, bank_id, 2500, "2026-12-02", "installment", "other")],
            )
            conn.execute(
                """INSERT INTO credit_card_payments(user_id,credit_card_id,invoice_month,account_id,transaction_id,payment_date,amount_cents,residual_transaction_id)
                   VALUES(1,?,'2026-10',?,41,'2026-10-20',4000,12)""", (card_id, bank_id),
            )
            conn.execute(
                """INSERT INTO revolving_loans(user_id,name,debt_type,currency,balance_cents,balance_date,source_card_id,source_residual_transaction_id,created_at)
                   VALUES (1,'Rotativo','card_revolving','BRL',6000,'2026-10-20',?,12,'2026-10-20'),
                          (1,'Cheque especial','overdraft','BRL',8000,'2026-11-30',NULL,NULL,'2026-11-30')""",
                (card_id,),
            )
            conn.execute(
                """INSERT INTO loans(id,user_id,name,installment_cents,remaining_installments,remaining_commitment_cents,next_due_date,
                   principal_balance_cents,principal_balance_date,created_at)
                   VALUES(1,1,'Financiamento',5000,5,25000,'2027-01-01',20000,'2026-11-30','2026-10-01')"""
            )
            conn.execute(
                """INSERT INTO loan_payment_links(user_id,loan_id,transaction_id,linked_at)
                   VALUES(1,1,42,'2026-12-01')"""
            )
            self.account(conn, 9000000, user_id=2)
        with patch("financeiro.net_worth.assemble_portfolio_positions", return_value=[
            {"currency": "BRL", "current_value_cents": 30000, "quote_status": "ok", "quote_date": "2026-12-18"},
        ]):
            result = get_net_worth(1, today=self.today)
        self.assertEqual(result["totals_brl"], {"cash": 96000, "investments": 30000, "debts": 37000, "net_worth": 89000})
        self.assertIn("overdraft", result["estimated"])
        self.assertEqual(result["cockpit_installments_by_currency"], {"BRL": 12500})
        breakdown, = result["debt_breakdown"]
        self.assertEqual(breakdown["amount_brl_cents"], result["totals_brl"]["debts"])
        self.assertEqual({group["kind"]: group["amount_cents"] for group in breakdown["groups"]}, {
            "installments": 2500, "negative_balances": 5000, "card_invoices": 6500,
            "loans": 20000, "overdrafts": 3000,
        })
        card_group = next(group for group in breakdown["groups"] if group["kind"] == "card_invoices")
        self.assertEqual(card_group["items"][0]["invoices"], [{"month": "2026-11", "amount_cents": 6500}])

    def test_fx_uses_one_rate_and_preserves_native_values_on_failure(self):
        with database.get_connection() as conn:
            self.account(conn, 10000)
            self.account(conn, 20000, "USD")
        with patch("financeiro.net_worth.get_ptax_rates", return_value={"2026-12-21": (5_000_000, "2026-12-18")}):
            result = get_net_worth(1, today=self.today)
        self.assertEqual(result["totals_brl"]["net_worth"], 110000)
        self.assertEqual(result["by_currency"][1]["fx_micros"], 5_000_000)
        self.assertEqual(result["by_currency"][1]["fx_date"], "2026-12-18")
        with patch("financeiro.net_worth.get_ptax_rates", side_effect=TransactionError("Sem PTAX")):
            result = get_net_worth(1, today=self.today)
        self.assertIsNone(result["totals_brl"])
        self.assertEqual(result["missing_fx"], ["USD"])
        self.assertEqual(result["by_currency"][1]["net_worth"], 20000)
        self.assertEqual(result["subtotal_brl"]["net_worth"], 10000)
        self.assertEqual(result["history"][-1]["partial_net_worth_cents"], 10000)

    def test_uses_effective_cash_and_keeps_unsettled_card_debt_after_archiving(self):
        with database.get_connection() as conn:
            bank_id = self.account(conn, 10000)
            card_id = conn.execute(
                """INSERT INTO credit_cards(user_id,name,issuer,currency,closing_day,due_day,limit_cents,archived_at)
                   VALUES(1,'Cartão','Banco','BRL',25,10,50000,'2026-12-15') RETURNING id"""
            ).fetchone()[0]
            conn.executemany(
                """INSERT INTO transactions(user_id,account_id,type,description,amount_cents,date,series_kind,reconciled_at)
                   VALUES(1,?,'expense','Movimento',?,'2026-12-01',?,?)""",
                [(bank_id, 3000, "single", None), (bank_id, 2000, "installment", None),
                 (bank_id, 1000, "installment", "2026-12-20")],
            )
            conn.execute(
                """INSERT INTO credit_card_transactions(user_id,credit_card_id,type,description,amount_cents,date,invoice_month)
                   VALUES(1,?,'expense','Compra',1500,'2026-12-01','2026-12')""", (card_id,),
            )
        result = get_net_worth(1, today=self.today)
        self.assertEqual(result["totals_brl"], {"cash": 6000, "investments": 0, "debts": 3500, "net_worth": 2500})

    def test_empty_ptax_does_not_break_the_position(self):
        with database.get_connection() as conn:
            self.account(conn, 20000, "EUR")
        with patch("financeiro.exchange_rates.read_json_url", return_value={"value": []}):
            result = get_net_worth(1, today=self.today)
        self.assertEqual(result["missing_fx"], ["EUR"])
        self.assertIsNone(result["totals_brl"])

    def test_history_preserves_recorded_month_and_reports_missing_months(self):
        with database.get_connection() as conn:
            bank_id = self.account(conn, 10000)
        get_net_worth(1, today=date(2026, 11, 20))
        with database.get_connection() as conn:
            conn.execute("UPDATE checking_accounts SET initial_balance_cents=15000 WHERE id=?", (bank_id,))
        result = get_net_worth(1, today=self.today)
        series = {point["month"]: point for point in result["history"]}
        self.assertEqual(len(series), 12)
        self.assertIsNone(series["2026-09"]["net_worth_cents"])
        self.assertEqual(series["2026-10"]["source"], "reconstructed")
        self.assertEqual((series["2026-11"]["as_of"], series["2026-11"]["net_worth_cents"]), ("2026-11-20", 10000))
        self.assertEqual(series["2026-12"]["net_worth_cents"], 15000)
        self.assertFalse(get_net_worth(2, today=self.today)["has_data"])

    def test_history_uses_portfolio_snapshot_then_cost_at_month_end(self):
        with database.get_connection() as conn:
            bank_id = self.account(conn, 10000)
            source_id = conn.execute(
                """INSERT INTO investment_opening_positions(user_id,account_id,asset_type,asset_identifier,
                       acquisition_date,total_cost_cents)
                   VALUES(1,?,'fixed_income','CDB','2026-10-18',20000) RETURNING id""", (bank_id,),
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO investment_monthly_snapshots(
                       user_id,snapshot_month,as_of_date,account_id,currency,asset_type,asset_identifier,asset_name,
                       cost_basis_cents,market_value_cents)
                   VALUES(1,'2026-10','2026-10-23',?,'BRL','fixed_income','CDB','CDB',20000,25000)""", (bank_id,),
            )
            conn.execute(
                """INSERT INTO investment_redemptions(
                       user_id,account_id,source_type,source_id,redeemed_value_cents,redeemed_cost_cents,date)
                   VALUES(1,?,'opening',?,11000,10000,'2026-11-19')""", (bank_id, source_id),
            )
        with patch("financeiro.net_worth.assemble_portfolio_positions", return_value=[]):
            history = {point["month"]: point for point in get_net_worth(1, today=self.today)["history"]}
        self.assertEqual(history["2026-10"]["net_worth_cents"], 35000)
        self.assertTrue(history["2026-10"]["estimated"])
        self.assertEqual(history["2026-11"]["net_worth_cents"], 20000)
        self.assertTrue(history["2026-11"]["estimated"])

    def test_reconstruction_is_persisted_and_refresh_preserves_observations(self):
        with database.get_connection() as conn:
            bank_id = self.account(conn, 10000)
        get_net_worth(1, today=date(2026, 11, 20))
        with database.get_connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT month, source FROM net_worth_monthly_snapshots ORDER BY month",
            ).fetchall()[0]["source"], "reconstructed")
            conn.execute("UPDATE checking_accounts SET initial_balance_cents=15000 WHERE id=?", (bank_id,))
        with patch("financeiro.net_worth._historical_investments", side_effect=AssertionError("Recalculou o cache")):
            cached = get_net_worth(1, today=self.today)
        refreshed = get_net_worth(1, today=self.today, refresh=True)
        cached_values = [p["net_worth_cents"] for p in cached["history"][-3:]]
        refreshed_values = [p["net_worth_cents"] for p in refreshed["history"][-3:]]
        self.assertEqual(cached_values, [10000, 10000, 15000])
        self.assertEqual(refreshed_values, [15000, 10000, 15000])

    def test_historical_loan_restores_contractual_payment_without_late_interest(self):
        with database.get_connection() as conn:
            bank_id = self.account(conn, 100000)
            conn.execute(
                """INSERT INTO loans(id,user_id,name,installment_cents,remaining_installments,remaining_commitment_cents,
                   next_due_date,created_at,updated_at)
                   VALUES(1,1,'Financiamento',5000,3,15000,'2027-01-01','2026-10-01','2026-12-03')""",
            )
            tx = conn.execute(
                """INSERT INTO transactions(user_id,account_id,type,description,amount_cents,date,reconciled_at)
                   VALUES(1,?,'expense','Parcela',5400,'2026-12-02','2026-12-03') RETURNING id""", (bank_id,),
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO loan_payment_links(user_id,loan_id,transaction_id,recognized,contractual_amount_cents,linked_at)
                   VALUES(1,1,?,1,5000,'2026-12-03')""", (tx,),
            )
        payload = get_net_worth(1, today=self.today)
        values = [point["net_worth_cents"] for point in payload["history"][-2:]]
        self.assertEqual(values, [80000, 79600])

    def test_history_skips_precoverage_months_and_recalculates_archived_imports(self):
        with database.get_connection() as conn:
            bank_id = self.account(conn, 10000)
            conn.execute("UPDATE checking_accounts SET created_at='2026-06-19' WHERE id=?", (bank_id,))
            conn.execute(
                """INSERT INTO investment_opening_positions(user_id,account_id,asset_type,asset_identifier,
                       acquisition_date,total_cost_cents)
                   VALUES(1,?,'fixed_income','CDB','2026-02-10',30000)""", (bank_id,),
            )
            conn.execute(
                """INSERT INTO transactions(user_id,account_id,type,description,amount_cents,date,archived_at)
                   VALUES(1,?,'expense','Importação cancelada',9000000,'2026-06-10','2026-07-03')""", (bank_id,),
            )
            card_id = conn.execute(
                """INSERT INTO credit_cards(user_id,name,issuer,currency,closing_day,due_day,limit_cents,created_at)
                   VALUES(1,'Cartão','Banco','BRL',25,10,50000,'2026-06-19') RETURNING id"""
            ).fetchone()[0]
            conn.executemany(
                """INSERT INTO credit_card_transactions(user_id,credit_card_id,type,description,amount_cents,date,invoice_month,archived_at)
                   VALUES(1,?,'expense','Compra',?,?,?,?)""",
                [(card_id, 2000, "2026-05-15", "2026-07", None),
                 (card_id, 6900300000000000000, "2026-06-10", "2026-07", "2026-07-01")],
            )
            conn.executemany(
                """INSERT INTO net_worth_monthly_snapshots
                   (user_id,month,as_of,captured_at,net_worth_cents,estimated,source)
                   VALUES (1,?,?,?, ?,1,?)""",
                [("2026-05", "2026-05-31", "2026-12-19", -6900300000000000000, "reconstructed"),
                 ("2026-06", "2026-06-30", "2026-12-19", -6900300000000000000, "reconstructed"),
                 ("2026-07", "2026-07-19", "2026-07-19", 39000, "snapshot")],
            )
        with patch("financeiro.net_worth.assemble_portfolio_positions", return_value=[]):
            result = get_net_worth(1, today=self.today)
        history = {point["month"]: point for point in result["history"]}
        self.assertEqual(history["2026-05"]["source"], "before_coverage")
        self.assertIsNone(history["2026-05"]["net_worth_cents"])
        self.assertEqual(history["2026-06"]["net_worth_cents"], 38000)
        self.assertEqual(history["2026-07"]["source"], "snapshot")
        self.assertEqual(history["2026-07"]["net_worth_cents"], 39000)
        with database.get_connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT net_worth_cents FROM net_worth_monthly_snapshots WHERE month='2026-06'",
            ).fetchone()[0], 38000)

    def test_route_uses_authenticated_user_not_query_parameters(self):
        self.assertEqual(resolve_route("GET", "/api/cockpit/net-worth"), "handle_cockpit_net_worth")
        handler = Mock(path="/api/cockpit/net-worth?user_id=2&refresh=1")
        handler.validate_read_source.return_value = True
        handler.require_user.return_value = {"id": 1}
        with patch("app.get_net_worth", return_value={"has_data": False}) as load:
            AppHandler.handle_cockpit_net_worth(handler)
        load.assert_called_once_with(1, refresh=True)
        handler.send_json.assert_called_once_with({"has_data": False})
