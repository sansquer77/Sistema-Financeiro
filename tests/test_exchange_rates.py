from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from financeiro import database
from financeiro.exchange_rates import _fetch_ptax_closes, calculate_exchange_preview, get_ptax_rates
from financeiro.portfolio_quotes import QuoteCache
from financeiro.transactions import TransactionError


class ExchangePreviewTest(unittest.TestCase):
    @mock.patch("financeiro.exchange_rates.get_exchange_rate_to_brl")
    def test_cross_rate_and_destination_amount_are_calculated_in_backend(self, get_rate) -> None:
        get_rate.side_effect = [Decimal("5.000000"), Decimal("6.250000")]
        preview = calculate_exchange_preview("USD", "EUR", "2026-08-31", "100,00")
        self.assertEqual(preview["rate"], "0.800000")
        self.assertEqual(preview["destination_amount"], "80.00")

    def test_manual_transfer_rate_uses_decimal_rounding_without_external_quote(self) -> None:
        preview = calculate_exchange_preview("BRL", "USD", "2026-08-31", "156,26", "0,217126")
        self.assertEqual(preview["rate"], "0.217126")
        self.assertEqual(preview["destination_amount"], "33.93")

    def test_ptax_selects_closing_by_reference_and_reuses_sqlite_on_failure(self) -> None:
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(mock.patch.object(database, "DATA_DIR", Path(tmp)))
        self.enterContext(mock.patch.object(database, "DB_PATH", Path(tmp) / "test.db"))
        database.initialize_database()
        cache = QuoteCache(connection_factory=database.get_connection, read_json=mock.Mock(), error_type=TransactionError)
        self.enterContext(mock.patch("financeiro.exchange_rates._ptax_cache", cache))
        olinda = {"value": [
            {"tipoBoletim": "Fechamento", "dataHoraCotacao": "2026-12-18 13:05:00", "cotacaoVenda": "5.20"},
            {"tipoBoletim": "Abertura", "dataHoraCotacao": "2026-12-21 10:05:00", "cotacaoVenda": "5.80"},
            {"tipoBoletim": "Fechamento", "dataHoraCotacao": "2026-12-21 13:05:00", "cotacaoVenda": "5.30"},
        ]}
        dates = ["2026-12-17", "2026-12-20", "2026-12-21"]
        expected = {"2026-12-20": (5_200_000, "2026-12-18"), "2026-12-21": (5_300_000, "2026-12-21")}
        with mock.patch("financeiro.exchange_rates.read_json_url", return_value=olinda) as fetch:
            self.assertEqual(get_ptax_rates("EUR", dates), expected)
            fetch.assert_called_once()
        cache.memory.clear()
        with mock.patch("financeiro.exchange_rates.read_json_url", side_effect=TransactionError("offline")):
            self.assertEqual(get_ptax_rates("EUR", dates, refresh=True), expected)

    def test_ptax_usd_falls_back_to_bacen_sgs_when_olinda_has_no_closing(self) -> None:
        with mock.patch("financeiro.exchange_rates.read_json_url", side_effect=[
            {"value": []}, [{"data": "21/12/2026", "valor": "5.6759"}],
        ]) as fetch:
            self.assertEqual(_fetch_ptax_closes("USD", date(2026, 11, 21), date(2026, 12, 21)),
                             {"2026-12-21": 5_675_900})
        self.assertIn("bcdata.sgs.1", fetch.call_args.args[0])
