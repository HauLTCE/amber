"""In-process unit tests for amber.config and all amber.cli subcommands/flags."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from amber.cli import main as cli_main
from amber.config import load_config, write_default_config
from amber.demo import build_demo_database


def _call_cli(*argv: str) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(list(argv))
    return code, out.getvalue(), err.getvalue()


class TestConfigLoader(unittest.TestCase):
    def test_load_default_when_missing_and_error_when_explicit_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(tmp)
            self.assertEqual(cfg.depth, 2)
            self.assertEqual(cfg.dialect, "sqlite")
            with self.assertRaises(FileNotFoundError):
                load_config(tmp, Path(tmp) / "missing.json")

    def test_load_valid_config_with_custom_fks_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "amber.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "depth": 3,
                        "parents_only": True,
                        "expand_ancestors": True,
                        "max_children_per_table": 25,
                        "max_total_rows": 1000,
                        "infer_fks": True,
                        "include_tables": ["orders", "order_items"],
                        "exclude_tables": ["audit_logs"],
                        "anonymize": True,
                        "strict_anonymize": True,
                        "seed": 77,
                        "salt": "team-salt",
                        "redact_columns": ["users.email"],
                        "keep_columns": ["users.id"],
                        "dialect": "postgres",
                        "include_schema": True,
                        "custom_fks": [
                            {
                                "from_table": "orders",
                                "from_cols": "user_id",
                                "to_table": "users",
                                "to_cols": "id",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cfg = load_config(tmp)
            self.assertEqual(cfg.depth, 3)
            self.assertTrue(cfg.parents_only)
            self.assertTrue(cfg.expand_ancestors)
            self.assertEqual(cfg.max_children_per_table, 25)
            self.assertEqual(cfg.max_total_rows, 1000)
            self.assertTrue(cfg.infer_fks)
            self.assertEqual(cfg.include_tables, ["orders", "order_items"])
            self.assertEqual(cfg.exclude_tables, ["audit_logs"])
            self.assertTrue(cfg.anonymize)
            self.assertTrue(cfg.strict_anonymize)
            self.assertEqual(cfg.seed, 77)
            self.assertEqual(cfg.salt, "team-salt")
            self.assertEqual(cfg.dialect, "postgres")
            self.assertEqual(len(cfg.custom_fks), 1)
            self.assertEqual(cfg.custom_fks[0].from_cols, ("user_id",))

    def test_invalid_configs_raise_value_error(self) -> None:
        bad_payloads = [
            "{not valid json",
            "[]",
            json.dumps({"dialect": "oracle"}),
            json.dumps({"depth": "2"}),
            json.dumps({"depth": -1}),
            json.dumps({"depth": 99}),
            json.dumps({"anonymize": "yes"}),
            json.dumps({"seed": True}),
            json.dumps({"exclude_tables": [123]}),
            json.dumps({"custom_fks": "not-a-list"}),
            json.dumps({"custom_fks": [{"from_table": "a", "to_table": "b", "from_cols": ["x"], "to_cols": ["y", "z"]}]}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for idx, payload in enumerate(bad_payloads):
                p = Path(tmp) / f"bad_{idx}.json"
                p.write_text(payload, encoding="utf-8")
                with self.assertRaises(ValueError, msg=f"Payload {idx} should fail"):
                    load_config(tmp, p)

    def test_write_default_config_force_and_file_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "amber.json"
            written = write_default_config(tmp)
            self.assertEqual(written, target)
            with self.assertRaises(FileExistsError):
                write_default_config(tmp)
            written_force = write_default_config(target, force=True)
            self.assertEqual(written_force, target)


class TestCliInProcess(unittest.TestCase):
    def test_no_args_prints_help(self) -> None:
        code, out, _ = _call_cli()
        self.assertEqual(code, 0)
        self.assertIn("amber", out)

    def test_doctor_and_demo_text_modes(self) -> None:
        code, out, _ = _call_cli("doctor")
        self.assertEqual(code, 0)
        self.assertIn("SQLite:", out)

        with tempfile.TemporaryDirectory() as tmp:
            demo_out = Path(tmp) / "demo.sql"
            code, out, _ = _call_cli("demo", "--out", str(demo_out))
            self.assertEqual(code, 0)
            self.assertIn("Verified:   PASS", out)
            self.assertTrue(demo_out.is_file())

    def test_pull_stdout_formats_and_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_path = tmp_dir / "staging.db"
            build_demo_database(db_path)

            # 1. SQL to stdout with anonymization + dialect postgres
            code, out, _ = _call_cli(
                "pull",
                "--db", str(db_path),
                "--target", "orders.id = 42",
                "--anonymize",
                "--dialect", "postgres",
                "--depth", "1",
                "--max-children", "5",
                "--max-rows", "100",
                "--seed", "11",
                "--redact-column", "companies.name",
                "--keep-column", "users.phone",
            )
            self.assertEqual(code, 0)
            self.assertIn("BEGIN;", out)
            self.assertIn('INSERT INTO "orders"', out)

            # 2. JSON to stdout and to file
            code, out, _ = _call_cli(
                "pull", "--db", str(db_path), "--target", "orders.id = 42", "--format", "json"
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["table_counts"]["orders"], 1)

            json_out = tmp_dir / "slice.json"
            code, out, _ = _call_cli(
                "pull", "--db", str(db_path), "--target", "orders.id = 42", "--format", "json", "--out", str(json_out)
            )
            self.assertEqual(code, 0)
            self.assertTrue(json_out.is_file())

            # 3. SQLite .db format (success + missing --out error)
            code, _, err = _call_cli(
                "pull", "--db", str(db_path), "--target", "orders.id = 42", "--format", "sqlite"
            )
            self.assertEqual(code, 1)
            self.assertIn("--out", err)

            out_db = tmp_dir / "slice.db"
            code, out, _ = _call_cli(
                "pull",
                "--db", str(db_path),
                "--target", "orders.id = 42",
                "--format", "sqlite",
                "--out", str(out_db),
                "--json",
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["format"], "sqlite")

            # 4. SQL to file (human-readable output) with --parents-only and --exclude-table
            seed_sql = tmp_dir / "seed.sql"
            code, out, _ = _call_cli(
                "pull",
                "--db", str(db_path),
                "--target", "orders.id = 42",
                "--parents-only",
                "--exclude-table", "payments",
                "--anonymize",
                "--include-schema",
                "--out", str(seed_sql),
            )
            self.assertEqual(code, 0)
            self.assertIn("Sliced", out)
            self.assertIn("Anonymized", out)

            # 5. verify human-readable pass & fail
            code, out, _ = _call_cli("verify", str(seed_sql))
            self.assertEqual(code, 0)
            self.assertIn("Verification OK", out)

            bad_sql = tmp_dir / "bad.sql"
            bad_sql.write_text(
                "CREATE TABLE p (id INT PRIMARY KEY);\n"
                "CREATE TABLE c (id INT PRIMARY KEY, pid INT REFERENCES p(id));\n"
                "INSERT INTO c (id, pid) VALUES (1, 999);\n",
                encoding="utf-8",
            )
            code, out, err = _call_cli("verify", str(bad_sql))
            self.assertEqual(code, 1)
            self.assertIn("Verification FAILED", out)

    def test_graph_text_and_mermaid_inproc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)

            code, out, _ = _call_cli("graph", "--db", str(db_path), "--format", "text")
            self.assertEqual(code, 0)
            self.assertIn("Insertion order:", out)

            code, out, _ = _call_cli("graph", "--db", str(db_path), "--format", "mermaid", "--infer-fks")
            self.assertEqual(code, 0)
            self.assertIn("erDiagram", out)


if __name__ == "__main__":
    unittest.main()
