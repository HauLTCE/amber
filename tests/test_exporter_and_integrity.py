"""Unit tests for SQL dialects, SQLite export, JSON export, Mermaid graph, and integrity checks."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from amber.demo import build_demo_database
from amber.exporter import (
    export_json,
    export_sql,
    export_sqlite,
    format_graph_mermaid,
    format_graph_text,
    format_sql_literal,
)
from amber.integrity import verify_slice
from amber.introspect import open_database
from amber.models import SliceConfig
from amber.slicer import slice_database


class TestExporterAndIntegrity(unittest.TestCase):
    def test_sql_literal_formatting_across_dialects(self) -> None:
        self.assertEqual(format_sql_literal(None, "sqlite"), "NULL")
        self.assertEqual(format_sql_literal(True, "postgres"), "TRUE")
        self.assertEqual(format_sql_literal(False, "sqlite"), "0")
        self.assertEqual(format_sql_literal(float("nan"), "sqlite"), "NULL")
        self.assertEqual(format_sql_literal(b"\xde\xad", "sqlite"), "X'dead'")
        self.assertEqual(format_sql_literal(b"\xde\xad", "postgres"), "'\\xdead'::bytea")
        self.assertEqual(format_sql_literal("a'b\nc", "mysql"), "'a\\'b\\nc'")

    def test_sql_dialects_sqlite_db_and_json_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "staging.db"
            build_demo_database(db_path)

            res = slice_database(str(db_path), ["orders.id = 42"], config=SliceConfig(depth=2, anonymize=True))

            sql_file = tmp_dir / "seed_sqlite.sql"
            sql_text = export_sql(res, dialect="sqlite", include_schema=True, out_path=sql_file)
            self.assertIn("PRAGMA foreign_keys = ON;", sql_text)
            rep = verify_slice(sql_file)
            self.assertTrue(rep.ok)
            self.assertEqual(rep.total_rows, res.total_rows)

            data_only = tmp_dir / "seed_data_only.sql"
            export_sql(res, dialect="sqlite", include_schema=False, out_path=data_only)
            rep2 = verify_slice(data_only, schema_sql_path=db_path)
            self.assertTrue(rep2.ok)
            self.assertEqual(rep2.total_rows, res.total_rows)

            pg_sql = export_sql(res, dialect="postgres", include_schema=False)
            self.assertIn("BEGIN;", pg_sql)
            self.assertIn('INSERT INTO "orders"', pg_sql)

            my_sql = export_sql(res, dialect="mysql", include_schema=False)
            self.assertIn("START TRANSACTION;", my_sql)
            self.assertIn("INSERT INTO `orders`", my_sql)

            with self.assertRaises(ValueError):
                export_sql(res, dialect="oracle")

            out_db = tmp_dir / "slice.db"
            export_sqlite(res, out_db)
            rep_db = verify_slice(out_db)
            self.assertTrue(rep_db.ok)
            self.assertEqual(rep_db.slice_type, "sqlite")
            self.assertEqual(rep_db.total_rows, res.total_rows)

            j_text = export_json(res)
            j_data = json.loads(j_text)
            self.assertEqual(j_data["total_rows"], res.total_rows)
            self.assertIn("orders", j_data["rows"])

    def test_verify_slice_error_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                verify_slice(tmp_dir / "nonexistent.sql")

            # Corrupt SQLite file
            bad_db = tmp_dir / "corrupt.db"
            bad_db.write_text("not a sqlite database", encoding="utf-8")
            rep = verify_slice(bad_db)
            self.assertFalse(rep.ok)
            self.assertIsNotNone(rep.error)

            # Data-only SQL verified against schema SQL file
            schema_sql = tmp_dir / "schema.sql"
            schema_sql.write_text("CREATE TABLE items (id INT PRIMARY KEY, name TEXT);", encoding="utf-8")
            data_sql = tmp_dir / "data.sql"
            data_sql.write_text("INSERT INTO items (id, name) VALUES (1, 'ok');", encoding="utf-8")
            rep_ok = verify_slice(data_sql, schema_sql_path=schema_sql)
            self.assertTrue(rep_ok.ok)
            self.assertEqual(rep_ok.total_rows, 1)

    def test_graph_text_and_mermaid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)
            conn, schema = open_database(db_path)
            try:
                txt = format_graph_text(schema)
                self.assertIn("Insertion order:", txt)
                self.assertIn("orders", txt)
                mmd = format_graph_mermaid(schema)
                self.assertIn("erDiagram", mmd)
                self.assertIn("users ||--o{ orders", mmd)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
