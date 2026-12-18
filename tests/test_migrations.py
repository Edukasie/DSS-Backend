
import sqlite3
import unittest
from unittest.mock import patch

import app.migrations as migrations
from app.migrations import apply_dss_migrations


class MigrationRollbackTests(unittest.TestCase):

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("PRAGMA foreign_keys = ON")

        self.conn.execute("""
            CREATE TABLE rollback_probe (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL
            )
        """)

    def tearDown(self):
        self.conn.close()

    def test_migration_failure_rolls_back_all_changes(self):
        def failing_migration(conn):
            conn.execute(
                "INSERT INTO rollback_probe (name) VALUES (?)",
                ("DATA_UJI",)
            )
            raise RuntimeError("Simulated migration failure")

        with patch(
            "app.migrations._apply_dss_migrations",
            side_effect=failing_migration
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Simulated migration failure"
            ):
                apply_dss_migrations(self.conn)

        count = self.conn.execute(
            "SELECT COUNT(*) FROM rollback_probe"
        ).fetchone()[0]

        self.assertEqual(count, 0)
        self.assertFalse(self.conn.in_transaction)

    def test_successful_migration_releases_savepoint(self):
        def successful_migration(conn):
            conn.execute(
                "INSERT INTO rollback_probe (name) VALUES (?)",
                ("DATA_UJI",)
            )

        with patch(
            "app.migrations._apply_dss_migrations",
            side_effect=successful_migration
        ):
            apply_dss_migrations(self.conn)

        count = self.conn.execute(
            "SELECT COUNT(*) FROM rollback_probe"
        ).fetchone()[0]

        self.assertEqual(count, 1)
        self.assertFalse(self.conn.in_transaction)

    def test_real_migration_sql_failure_rolls_back_schema_changes(self):
        # Siapkan struktur tabel lama yang dibutuhkan migrasi.
        self.conn.execute("""
            CREATE TABLE departments (
                id INTEGER PRIMARY KEY
            )
        """)

        self.conn.execute("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                department_id INTEGER
            )
        """)

        self.conn.execute("""
            CREATE TABLE ss_submissions (
                id INTEGER PRIMARY KEY,
                department_id INTEGER,
                status TEXT
            )
        """)

        original_execute_script = migrations._execute_script

        def execute_then_fail(conn, script):
            original_execute_script(conn, script)
            raise RuntimeError("Simulated SQL migration failure")

        with patch(
            "app.migrations._execute_script",
            side_effect=execute_then_fail
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Simulated SQL migration failure"
            ):
                apply_dss_migrations(self.conn)

        # Perubahan kolom sebelum SQL pertama harus ikut rollback.
        user_columns = {
            row[1]
            for row in self.conn.execute(
                "PRAGMA table_info(users)"
            ).fetchall()
        }

        self.assertNotIn("profile_photo", user_columns)

        # Tabel schema_migrations yang dibuat SQL pertama harus hilang.
        schema_migrations_exists = self.conn.execute("""
            SELECT COUNT(*)
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'schema_migrations'
        """).fetchone()[0]

        self.assertEqual(schema_migrations_exists, 0)

        # Tidak boleh ada transaksi yang tertinggal.
        self.assertFalse(self.conn.in_transaction)


if __name__ == "__main__":
    unittest.main()
