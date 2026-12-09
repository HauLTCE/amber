"""Unit tests for bidirectional FK slicing, ancestor isolation, composite keys, and cycles."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from amber.demo import build_demo_database
from amber.exporter import export_sql
from amber.integrity import verify_slice
from amber.models import SliceConfig
from amber.slicer import slice_database


class TestSlicerAndCycles(unittest.TestCase):
    def test_demo_db_one_row_slice_does_not_explode_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)

            res = slice_database(str(db_path), ["orders.id = 42"], config=SliceConfig(depth=2))
            self.assertEqual(res.table_counts["orders"], 1)
            self.assertEqual(res.table_counts["companies"], 1)
            self.assertEqual(res.table_counts["subscriptions"], 1)
            self.assertEqual(res.table_counts["plans"], 1)
            self.assertEqual(res.table_counts["order_items"], 2)
            self.assertEqual(res.table_counts["payments"], 1)
            self.assertLessEqual(res.total_rows, 15)
            self.assertGreater(res.source_total_rows, 300)

    def test_parents_only_skips_children(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)

            res = slice_database(str(db_path), ["orders.id = 42"], config=SliceConfig(parents_only=True))
            self.assertEqual(res.table_counts["orders"], 1)
            self.assertNotIn("order_items", res.table_counts)
            self.assertNotIn("payments", res.table_counts)
            self.assertIn("users", res.table_counts)
            self.assertIn("companies", res.table_counts)

    def test_expand_ancestors_and_table_filters_and_caps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)

            # Truncation with max_children_per_table=1 on orders -> order_items (has 2 items)
            res_cap = slice_database(
                str(db_path),
                ["orders.id = 42"],
                config=SliceConfig(depth=2, max_children_per_table=1),
            )
            self.assertEqual(res_cap.table_counts["order_items"], 1)
            self.assertEqual(res_cap.truncated_tables.get("order_items"), 1)

            # include_tables restricts child crawling
            res_inc = slice_database(
                str(db_path),
                ["orders.id = 42"],
                config=SliceConfig(depth=2, include_tables=["payments"]),
            )
            self.assertIn("payments", res_inc.table_counts)
            self.assertNotIn("order_items", res_inc.table_counts)

            # expand_ancestors crawls siblings under the same user/company
            res_exp = slice_database(
                str(db_path),
                ["orders.id = 42"],
                config=SliceConfig(depth=2, expand_ancestors=True),
            )
            self.assertGreater(res_exp.table_counts["orders"], 1)

            # Global max_total_rows=1 still keeps mandatory target + parents, drops optional children
            res_max = slice_database(
                str(db_path),
                ["orders.id = 42"],
                config=SliceConfig(depth=2, max_total_rows=1),
            )
            self.assertEqual(res_max.table_counts["orders"], 1)
            self.assertIn("users", res_max.table_counts)
            self.assertNotIn("order_items", res_max.table_counts)

    def test_self_fk_cycle_and_cross_table_cycle_verify_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cycles.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    manager_id INTEGER REFERENCES users(id),
                    featured_order_id INTEGER REFERENCES orders(id)
                );
                CREATE TABLE orders (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    total REAL NOT NULL
                );
                INSERT INTO users (id, name, manager_id, featured_order_id) VALUES (1, 'Alice', 1, NULL);
                INSERT INTO users (id, name, manager_id, featured_order_id) VALUES (2, 'Bob', 1, NULL);
                INSERT INTO users (id, name, manager_id, featured_order_id) VALUES (3, 'Carol', 2, NULL);
                INSERT INTO orders (id, user_id, total) VALUES (10, 3, 99.5);
                UPDATE users SET manager_id = 3, featured_order_id = 10 WHERE id = 2;
                UPDATE users SET featured_order_id = 10 WHERE id = 3;
                """
            )
            conn.commit()
            conn.close()

            res = slice_database(str(db_path), ["orders.id = 10"], config=SliceConfig(depth=1))
            self.assertGreaterEqual(len(res.deferred_updates), 1)
            sql_out = Path(tmp) / "cyclic_seed.sql"
            export_sql(res, dialect="sqlite", include_schema=True, out_path=sql_out)

            report = verify_slice(sql_out)
            self.assertTrue(report.ok, f"Verification failed: {report.to_dict()}")
            self.assertEqual(report.fk_violations, [])
            self.assertEqual(report.table_counts["orders"], 1)

    def test_table_without_pk_and_without_rowid_and_empty_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "nopk.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE tags (tag TEXT PRIMARY KEY) WITHOUT ROWID;
                CREATE TABLE notes (title TEXT, tag TEXT REFERENCES tags(tag));
                INSERT INTO tags VALUES ('bug');
                INSERT INTO notes VALUES ('Investigate', 'bug');
                """
            )
            conn.commit()
            conn.close()

            res = slice_database(str(db_path), ["notes.title = 'Investigate'"])
            self.assertEqual(res.table_counts["notes"], 1)
            self.assertEqual(res.table_counts["tags"], 1)

            res_wr = slice_database(str(db_path), ["tags.tag = 'bug'"])
            self.assertEqual(res_wr.table_counts["tags"], 1)

            res_empty = slice_database(str(db_path), ["tags.tag = 'missing'"])
            self.assertEqual(res_empty.total_rows, 0)
            self.assertTrue(any("0 rows" in w for w in res_empty.warnings))

    def test_composite_target_and_in_selector(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)

            res_in = slice_database(str(db_path), ["orders.id IN (1, 2)"], config=SliceConfig(parents_only=True))
            self.assertEqual(res_in.table_counts["orders"], 2)

            res_comp = slice_database(
                str(db_path),
                ["order_items.order_id = 42 AND order_items.line_no = 1"],
                config=SliceConfig(parents_only=True),
            )
            self.assertEqual(res_comp.table_counts["order_items"], 1)
            self.assertEqual(res_comp.table_counts["orders"], 1)
            self.assertEqual(res_comp.table_counts["products"], 1)

    def test_invalid_target_expression_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)
            for bad in [
                "",
                "id = 1",
                "nonexistent.id = 1",
                "orders.no_such_col = 1",
                "orders.id = 1; DROP TABLE orders",
                "orders.id = 1 AND users.id = 2",
                "orders.id IN ()",
                "orders.id",
            ]:
                with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                    slice_database(str(db_path), [bad])


if __name__ == "__main__":
    unittest.main()
