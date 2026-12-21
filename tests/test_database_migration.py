from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest import mock

from financeiro import database
from financeiro import database_migrations
from financeiro.loans import list_loans
from financeiro.net_worth import get_net_worth


class DatabaseV2MigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.original_data_dir = database.DATA_DIR
        self.original_db_path = database.DB_PATH
        database.DATA_DIR = Path(self.tempdir.name)
        database.DB_PATH = database.DATA_DIR / "finance.db"

    def tearDown(self) -> None:
        database.DATA_DIR = self.original_data_dir
        database.DB_PATH = self.original_db_path
        self.tempdir.cleanup()

    def test_new_database_starts_at_v2_schema_version(self) -> None:
        database.initialize_database()

        self.assertTrue(database.DB_PATH.exists())
        self.assertEqual(self.schema_version(database.DB_PATH), database.SCHEMA_VERSION)
        self.assertFalse(self.backup_path.exists())
        with database.get_connection() as conn:
            migrations = conn.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version"
            ).fetchall()
        self.assertEqual(
            [
                (database.BASELINE_SCHEMA_VERSION, "v2_baseline"),
                (20001, "sqlite_operational_hardening"),
                (20002, "backup_settings"),
                (20003, "portfolio_quantity_precision"),
                (20004, "financial_goals"),
                (20005, "loans"),
                (20006, "category_system_keys"),
                (20007, "reconciled_loan_payments"),
                (20008, "loan_amortization_system"),
                (20009, "indexed_loan_contract_terms"),
                (20010, "revolving_loans"),
                (20011, "financial_goal_asset_links"),
                (20012, "ai_provider_settings"),
                (20013, "loan_payment_contractual_amount"),
                (20014, "credit_card_invoice_reopening"),
                (20015, "credit_card_payment_residual_link"),
                (20016, "net_worth_monthly_snapshots"),
                (20017, "net_worth_snapshot_source"),
                (20018, "net_worth_calculation_version"),
                (20019, "historical_sac_installments"),
                (20020, "historical_sac_recognition_ties"),
            ],
            [(row["version"], row["name"]) for row in migrations],
        )

    def test_baseline_database_advances_through_incremental_migration(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            conn.execute("DROP TABLE schema_migrations")
            conn.execute(f"PRAGMA user_version = {database.BASELINE_SCHEMA_VERSION}")
            conn.execute(
                "INSERT INTO users (name, email, password_hash) VALUES ('Ana', 'ana@example.com', 'hash')"
            )

        database.initialize_database()

        self.assertEqual(self.schema_version(database.DB_PATH), database.SCHEMA_VERSION)
        with database.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
            versions = [
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")
            ]
        self.assertEqual(
            versions,
            [database.BASELINE_SCHEMA_VERSION, 20001, 20002, 20003, 20004, 20005,
             20006, 20007, 20008, 20009, 20010, 20011, 20012, 20013, 20014, 20015, 20016, 20017, 20018, 20019, 20020],
        )
        with database.get_connection() as conn:
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'backup_settings'"
                ).fetchone()
            )
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'financial_goals'"
                ).fetchone()
            )

    def test_net_worth_migration_marks_existing_rows_as_observed(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            conn.execute("ALTER TABLE net_worth_monthly_snapshots DROP COLUMN source")
            conn.execute("ALTER TABLE net_worth_monthly_snapshots DROP COLUMN calculation_version")
            conn.execute("DELETE FROM schema_migrations WHERE version >= 20017")
            conn.execute("PRAGMA user_version = 20016")
            conn.execute("INSERT INTO users(id,name,email,password_hash) VALUES(1,'Ana','ana@example.com','hash')")
            conn.execute(
                """INSERT INTO net_worth_monthly_snapshots
                   (user_id,month,as_of,captured_at,net_worth_cents,estimated)
                   VALUES(1,'2026-10','2026-10-20','2026-10-20T12:00:00',12345,0)""",
            )
        database.initialize_database()
        with database.get_connection() as conn:
            row = conn.execute(
                "SELECT source, calculation_version, net_worth_cents FROM net_worth_monthly_snapshots",
            ).fetchone()
        self.assertEqual(tuple(row), ("snapshot", 1, 12345))

    def prepare_sac_history(self, conn, *, source_version, indexer="none"):
        conn.execute("DELETE FROM schema_migrations WHERE version>?", (source_version,))
        conn.execute(f"PRAGMA user_version = {source_version}")
        conn.execute("UPDATE schema_migrations SET applied_at='2026-12-01 10:00:00' WHERE version=20013")
        conn.execute("INSERT INTO users(id,name,email,password_hash) VALUES(1,'Ana','ana@example.com','hash')")
        conn.execute(
            """INSERT INTO checking_accounts(id,user_id,name,bank_name,initial_balance_cents,created_at)
               VALUES(1,1,'Conta','Banco',200000,'2026-09-01')""",
        )
        conn.execute(
            """INSERT INTO loans(id,user_id,name,amortization_system,installment_cents,remaining_installments,
                   remaining_commitment_cents,monthly_rate_micros,next_due_date,created_at,indexer)
               VALUES(1,1,'SAC','sac',10800,8,83600,10000,'2026-12-10','2026-09-01',?)""", (indexer,),
        )
        for identifier, payment_date, cents in [(1, "2026-10-10", 11000), (2, "2026-11-10", 10900)]:
            recognized_at = f"{payment_date} 12:00:00"
            conn.execute(
                """INSERT INTO transactions(id,user_id,account_id,type,description,amount_cents,date,reconciled_at)
                   VALUES(?,1,1,'expense','Pagamento',?,?,?)""", (identifier, cents, payment_date, recognized_at),
            )
            conn.execute(
                """INSERT INTO loan_payment_links(user_id,loan_id,transaction_id,recognized,linked_at,contractual_amount_cents)
                   VALUES(1,1,?,1,?,?)""", (identifier, recognized_at, 10800 if source_version >= 20013 else None),
            )

    def test_migration_recovers_each_sac_installment_before_initial_backfill(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            self.prepare_sac_history(conn, source_version=20012)
            conn.execute("ALTER TABLE loan_payment_links DROP COLUMN contractual_amount_cents")
        database.initialize_database()
        loan, = list_loans(1)
        self.assertEqual([payment["contractual_amount_cents"] for payment in loan["payments"]], [10900, 11000])
        self.assertEqual(loan["contractual_paid_cents"], 21900)
        self.assertEqual(loan["late_interest_paid_cents"], 0)
        self.assertEqual(loan["total_nominal_cents"], 105500)
        history = get_net_worth(1, today=date(2026, 12, 21))["history"]
        self.assertEqual([point["net_worth_cents"] for point in history[-4:]], [100000, 99000, 98100, 98100])

    def test_sac_repair_keeps_later_explicit_amount_and_actual_late_interest(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            self.prepare_sac_history(conn, source_version=20018)
            conn.execute("UPDATE loans SET installment_cents=10700,remaining_installments=7,remaining_commitment_cents=72800")
            conn.execute("UPDATE transactions SET amount_cents=11200 WHERE id=1")
            conn.execute(
                """INSERT INTO transactions(id,user_id,account_id,type,description,amount_cents,date,reconciled_at)
                   VALUES(3,1,1,'expense','Pagamento',10800,'2026-12-10','2026-12-10 12:00:00')""",
            )
            conn.execute(
                """INSERT INTO loan_payment_links(user_id,loan_id,transaction_id,recognized,linked_at,contractual_amount_cents)
                   VALUES(1,1,3,1,'2026-12-10 12:00:00',10800)""",
            )
        database.initialize_database()
        loan, = list_loans(1)
        self.assertEqual([payment["contractual_amount_cents"] for payment in loan["payments"]], [10800, 10900, 11000])
        self.assertEqual(loan["late_interest_paid_cents"], 200)
        self.assertEqual(loan["contractual_paid_cents"], 32700)

    def test_sac_repair_does_not_assume_legacy_indexed_payment_interest(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            self.prepare_sac_history(conn, source_version=20018, indexer="ipca")
        database.initialize_database()
        loan, = list_loans(1)
        self.assertEqual([payment["contractual_amount_cents"] for payment in loan["payments"]], [None, None])
        self.assertEqual(loan["unclassified_payment_cents"], 21900)
        self.assertEqual(loan["late_interest_paid_cents"], 0)

    def test_sac_repair_stops_at_an_audited_contract_change(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            self.prepare_sac_history(conn, source_version=20018)
            conn.execute(
                """INSERT INTO operation_logs(user_id,module,operation_type,entity_type,entity_id,description,created_at)
                   VALUES(1,'loans','update','loan','1','Contrato revisado','2026-10-20 12:00:00')""",
            )
        database.initialize_database()
        loan, = list_loans(1)
        self.assertEqual([payment["contractual_amount_cents"] for payment in loan["payments"]], [10900, None])
        self.assertEqual(loan["unclassified_payment_cents"], 11000)

    def test_sac_migration_leaves_tied_recognitions_unclassified(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            self.prepare_sac_history(conn, source_version=20018)
            conn.execute(
                """UPDATE transactions SET reconciled_at='2026-11-15 12:00:00',
                          amount_cents=CASE id WHEN 1 THEN 10900 ELSE 11000 END""",
            )
        database.initialize_database()
        loan, = list_loans(1)
        self.assertEqual([payment["contractual_amount_cents"] for payment in loan["payments"]], [None, None])
        self.assertEqual(loan["unclassified_payment_cents"], 21900)
        self.assertEqual(loan["late_interest_paid_cents"], 0)

    def test_sac_repair_clears_tied_backfill_and_recovers_payment_before_it(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            self.prepare_sac_history(conn, source_version=20019)
            conn.execute("UPDATE transactions SET reconciled_at='2026-11-15 12:00:00'")
            conn.execute("UPDATE loan_payment_links SET contractual_amount_cents=CASE id WHEN 1 THEN 11000 ELSE 10900 END")
            conn.execute(
                """INSERT INTO transactions(id,user_id,account_id,type,description,amount_cents,date,reconciled_at)
                   VALUES(3,1,1,'expense','Pagamento',11100,'2026-09-10','2026-09-10 12:00:00')""",
            )
            conn.execute(
                """INSERT INTO loan_payment_links(user_id,loan_id,transaction_id,recognized,linked_at,contractual_amount_cents)
                   VALUES(1,1,3,1,'2026-09-10 12:00:00',10800)""",
            )
            conn.execute(
                """INSERT INTO net_worth_monthly_snapshots
                   (user_id,month,as_of,captured_at,net_worth_cents,estimated,source,calculation_version)
                   VALUES(1,'2026-10','2026-10-31','2026-12-20',99000,1,'reconstructed',3)""",
            )
        database.initialize_database()
        loan, = list_loans(1)
        self.assertEqual([payment["contractual_amount_cents"] for payment in loan["payments"]], [None, None, 11100])
        self.assertEqual(loan["unclassified_payment_cents"], 21900)
        self.assertEqual(loan["late_interest_paid_cents"], 0)
        history = get_net_worth(1, today=date(2026, 12, 21))["history"]
        self.assertEqual(history[-3]["net_worth_cents"], 83400)
        self.assertTrue(history[-3]["estimated"])

    def test_sac_repair_preserves_recorded_amounts_in_a_tie(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            self.prepare_sac_history(conn, source_version=20019)
            conn.execute("UPDATE transactions SET reconciled_at='2026-12-02 12:00:00'")
            conn.execute("UPDATE loan_payment_links SET contractual_amount_cents=CASE id WHEN 1 THEN NULL ELSE 10900 END")
        database.initialize_database()
        loan, = list_loans(1)
        self.assertEqual([payment["contractual_amount_cents"] for payment in loan["payments"]], [10900, None])
        self.assertEqual(loan["unclassified_payment_cents"], 11000)

    def test_financial_goal_asset_link_migration_adds_identity_column_and_index(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            conn.execute("DROP INDEX idx_financial_goal_funding_asset")
            conn.execute("ALTER TABLE financial_goal_funding_sources DROP COLUMN asset_key")
            conn.execute("DELETE FROM schema_migrations WHERE version = 20011")
            conn.execute("PRAGMA user_version = 20010")

        database.initialize_database()

        with database.get_connection() as conn:
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(financial_goal_funding_sources)")
            }
            index = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_financial_goal_funding_asset'"
            ).fetchone()
        self.assertIn("asset_key", columns)
        self.assertIsNotNone(index)
        self.assertEqual(self.schema_version(database.DB_PATH), database.SCHEMA_VERSION)

    def test_quantity_precision_migration_preserves_existing_portfolio_values(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            conn.execute("INSERT INTO users (name, email, password_hash) VALUES ('Ana', 'ana@example.com', 'hash')")
            user_id = conn.execute("SELECT id FROM users").fetchone()[0]
            conn.execute(
                """INSERT INTO checking_accounts (
                    user_id, name, bank_name, account_type, currency
                ) VALUES (?, 'Carteira', 'Banco', 'investment', 'BRL')""",
                (user_id,),
            )
            account_id = conn.execute("SELECT id FROM checking_accounts").fetchone()[0]
            conn.execute(
                """INSERT INTO investment_opening_positions (
                    user_id, account_id, asset_type, asset_identifier,
                    acquisition_date, quantity_micros, total_cost_cents
                ) VALUES (?, ?, 'crypto', 'ETH', '2026-01-01', 28649, 10000)""",
                (user_id, account_id),
            )
            conn.execute("DELETE FROM schema_migrations WHERE version = 20003")
            conn.execute("PRAGMA user_version = 20002")

        database.initialize_database()

        with database.get_connection() as conn:
            stored = conn.execute(
                "SELECT quantity_micros FROM investment_opening_positions"
            ).fetchone()[0]
        self.assertEqual(stored, 2_864_900)

    def test_legacy_database_with_portfolio_applies_quantity_precision(self) -> None:
        database.create_database(database.DB_PATH)
        with database.get_connection() as conn:
            conn.execute(
                "INSERT INTO users (name, email, password_hash) VALUES ('Ana', 'ana@example.com', 'hash')"
            )
            user_id = conn.execute("SELECT id FROM users").fetchone()[0]
            conn.execute(
                """INSERT INTO checking_accounts (
                    user_id, name, bank_name, account_type, currency
                ) VALUES (?, 'Carteira', 'Banco', 'investment', 'BRL')""",
                (user_id,),
            )
            account_id = conn.execute("SELECT id FROM checking_accounts").fetchone()[0]
            conn.execute(
                """INSERT INTO investment_opening_positions (
                    user_id, account_id, asset_type, asset_identifier,
                    acquisition_date, quantity_micros, total_cost_cents
                ) VALUES (?, ?, 'crypto', 'ETH', '2026-01-01', 28649, 10000)""",
                (user_id, account_id),
            )
            conn.execute("DELETE FROM schema_migrations")
            conn.execute("PRAGMA user_version = 0")

        database.initialize_database()

        self.assertTrue(self.backup_path.exists())
        self.assertEqual(self.schema_version(database.DB_PATH), database.SCHEMA_VERSION)
        with database.get_connection() as conn:
            stored = conn.execute(
                "SELECT quantity_micros FROM investment_opening_positions"
            ).fetchone()[0]
        self.assertEqual(stored, 2_864_900)

    def test_incremental_migration_rolls_back_version_and_history_on_failure(self) -> None:
        database.initialize_database()
        with database.get_connection() as conn:
            conn.execute("DELETE FROM schema_migrations WHERE version = ?", (database.SCHEMA_VERSION,))
            conn.execute(f"PRAGMA user_version = {database.SCHEMA_VERSION - 1}")

        def fail_migration(conn):
            conn.execute("CREATE TABLE should_rollback (id INTEGER PRIMARY KEY)")
            raise sqlite3.DatabaseError("falha simulada")

        with mock.patch.dict(
            database_migrations.INCREMENTAL_MIGRATIONS,
            {database.SCHEMA_VERSION: ("failing", fail_migration)},
            clear=True,
        ):
            with self.assertRaises(sqlite3.DatabaseError):
                database.initialize_database()

        self.assertEqual(self.schema_version(database.DB_PATH), database.SCHEMA_VERSION - 1)
        with closing(sqlite3.connect(database.DB_PATH)) as conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'should_rollback'"
                ).fetchone()
            )

    def test_reopening_v2_database_skips_schema_compatibility(self) -> None:
        database.initialize_database()

        with mock.patch.object(database, "create_database") as create_database:
            database.initialize_database()

        create_database.assert_not_called()
        self.assertFalse(self.backup_path.exists())

    def test_schema_version_is_read_from_path_with_spaces(self) -> None:
        spaced_dir = database.DATA_DIR / "Sistema Financeiro v2"
        spaced_dir.mkdir()
        spaced_db = spaced_dir / "finance.db"
        with closing(sqlite3.connect(spaced_db)) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA user_version = 0")
            conn.commit()

        self.assertEqual(database_migrations.read_schema_version(spaced_db), 0)

    def test_connection_policy_uses_wal_full_durability_and_foreign_keys(self) -> None:
        database.initialize_database()

        with database.get_connection() as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(
                conn.execute("PRAGMA busy_timeout").fetchone()[0],
                database.SQLITE_BUSY_TIMEOUT_MS,
            )

    def test_startup_optimizer_creates_query_planner_statistics(self) -> None:
        database.initialize_database()

        with database.get_connection() as conn:
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_stat1'"
                ).fetchone()
            )

    def test_wal_keeps_reads_available_during_a_short_write(self) -> None:
        database.initialize_database()

        with database.get_connection() as writer, database.get_connection() as reader:
            database.begin_immediate(writer)
            writer.execute(
                "INSERT INTO users (name, email, password_hash) VALUES ('Ana', 'ana@example.com', 'hash')"
            )
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)
            writer.commit()
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)

    def test_legacy_database_is_preserved_and_promoted_under_stable_name(self) -> None:
        self.create_legacy_database()

        database.initialize_database()

        self.assertTrue(database.DB_PATH.exists())
        self.assertTrue(self.backup_path.exists())
        self.assertEqual(self.schema_version(database.DB_PATH), database.SCHEMA_VERSION)
        self.assertEqual(self.schema_version(self.backup_path), 0)
        with closing(sqlite3.connect(database.DB_PATH)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
            self.assertEqual(
                conn.execute("SELECT payload_enc FROM secure_configs").fetchone()[0],
                '{"ciphertext":"segredo-criptografado"}',
            )
            conn.execute(
                "INSERT INTO secure_configs (user_id, config_type, payload_enc) VALUES (1, 'backup_password', '{}')"
            )

    def test_reopening_migrated_database_does_not_replace_backup(self) -> None:
        self.create_legacy_database()
        database.initialize_database()
        original_backup = self.backup_path.read_bytes()

        database.initialize_database()

        self.assertEqual(self.backup_path.read_bytes(), original_backup)

    def test_existing_backup_blocks_legacy_migration_without_overwrite(self) -> None:
        self.create_legacy_database()
        self.backup_path.write_bytes(b"backup-existente")

        with self.assertRaises(database.DatabaseMigrationError):
            database.initialize_database()

        self.assertEqual(self.schema_version(database.DB_PATH), 0)
        self.assertEqual(self.backup_path.read_bytes(), b"backup-existente")

    def test_unknown_schema_version_is_rejected_without_changes(self) -> None:
        database.initialize_database()
        with closing(sqlite3.connect(database.DB_PATH)) as conn:
            conn.execute("PRAGMA user_version = 30000")
            conn.commit()

        with self.assertRaises(database.DatabaseMigrationError):
            database.initialize_database()

        self.assertEqual(self.schema_version(database.DB_PATH), 30000)
        self.assertFalse(self.backup_path.exists())

    def test_validation_failure_keeps_legacy_database_in_place(self) -> None:
        self.create_legacy_database()

        with mock.patch.object(
            database_migrations,
            "_validate_database",
            side_effect=database_migrations.DatabaseMigrationError("falha simulada"),
        ):
            with self.assertRaises(database.DatabaseMigrationError):
                database.initialize_database()

        self.assertEqual(self.schema_version(database.DB_PATH), 0)
        self.assertFalse(self.backup_path.exists())
        self.assertFalse((database.DATA_DIR / database.MIGRATION_WORK_NAME).exists())
        self.assertFalse((database.DATA_DIR / database.MIGRATION_CANDIDATE_NAME).exists())

    def test_second_promotion_failure_restores_legacy_name(self) -> None:
        self.create_legacy_database()
        real_replace = database.os.replace
        calls = 0

        def fail_candidate_promotion(source, destination):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("falha simulada")
            return real_replace(source, destination)

        with mock.patch.object(database.os, "replace", side_effect=fail_candidate_promotion):
            with self.assertRaises(database.DatabaseMigrationError):
                database.initialize_database()

        self.assertTrue(database.DB_PATH.exists())
        self.assertEqual(self.schema_version(database.DB_PATH), 0)
        self.assertFalse(self.backup_path.exists())

    def test_genuine_legacy_database_migrates_with_compatibility(self) -> None:
        self.create_genuine_legacy_database()

        database.initialize_database()

        self.assertTrue(database.DB_PATH.exists())
        self.assertTrue(self.backup_path.exists())
        self.assertEqual(self.schema_version(database.DB_PATH), database.SCHEMA_VERSION)

        with closing(sqlite3.connect(database.DB_PATH)) as conn:
            # sessions.token foi migrado para sessions.token_hash
            columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
            self.assertIn("token_hash", columns)
            self.assertNotIn("token", columns)
            self.assertEqual(
                conn.execute(
                    "SELECT token_hash FROM sessions WHERE user_id = 1"
                ).fetchone()[0],
                "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
            )

            # transactions ganhou colunas novas
            tx_columns = {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
            self.assertIn("category_id", tx_columns)
            self.assertIn("subcategory_id", tx_columns)
            self.assertIn("tag_id", tx_columns)
            self.assertIn("amount_brl_cents", tx_columns)

            # consultor_analyses ganhou created_date
            consultor_columns = {row[1] for row in conn.execute("PRAGMA table_info(consultor_analyses)")}
            self.assertIn("created_date", consultor_columns)

            # categorias ganhou constraint UNIQUE (user_id, group_type, name)
            table_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'categories'"
            ).fetchone()[0]
            self.assertIn("UNIQUE (user_id, group_type, name)", table_sql)

    @property
    def backup_path(self) -> Path:
        return database.DATA_DIR / database.LEGACY_BACKUP_NAME

    def create_legacy_database(self) -> None:
        database.create_database(database.DB_PATH)
        with closing(sqlite3.connect(database.DB_PATH)) as conn:
            user_id = conn.execute(
                "INSERT INTO users (name, email, password_hash) VALUES ('Ana', 'ana@example.com', 'hash')"
            ).lastrowid
            conn.execute(
                """
                INSERT INTO secure_configs (user_id, config_type, payload_enc)
                VALUES (?, 'ai', ?)
                """,
                (user_id, '{"ciphertext":"segredo-criptografado"}'),
            )
            conn.execute("PRAGMA user_version = 0")
            conn.commit()

    def create_genuine_legacy_database(self) -> None:
        """Create a v1-like database with old tables, columns and constraints."""
        database.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(database.DB_PATH)) as conn:
            conn.executescript(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE checking_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    bank_name TEXT NOT NULL,
                    initial_balance_cents INTEGER NOT NULL DEFAULT 0,
                    current_balance_cents INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    type TEXT NOT NULL CHECK (type IN ('income', 'expense', 'transfer')),
                    description TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL,
                    date TEXT NOT NULL,
                    account_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE consultor_analyses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    analysis_id TEXT NOT NULL,
                    analysis_output TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            conn.execute(
                "INSERT INTO users (name, email, password_hash) VALUES ('Ana', 'ana@example.com', 'hash')"
            )
            conn.execute("INSERT INTO sessions (token, user_id) VALUES ('foo', 1)")
            conn.execute(
                "INSERT INTO checking_accounts (id, user_id, name, bank_name) VALUES (1, 1, 'Conta principal', 'Banco')"
            )
            conn.execute(
                "INSERT INTO categories (id, user_id, name) VALUES (1, 1, 'Moradia')"
            )
            conn.execute(
                """
                INSERT INTO transactions (user_id, type, description, amount_cents, date, account_id)
                VALUES (1, 'expense', 'Aluguel', 100000, '2024-01-05', 1)
                """
            )
            conn.execute(
                "INSERT INTO consultor_analyses (user_id, analysis_id, analysis_output) VALUES (1, 'abc', '{}')"
            )
            conn.execute("PRAGMA user_version = 0")
            conn.commit()

    @staticmethod
    def schema_version(path: Path) -> int:
        with closing(sqlite3.connect(path)) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
