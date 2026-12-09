"""CLI contract, packaging, determinism, and end-to-end tests for Amber."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import tomllib
import unittest

from amber.demo import build_demo_database

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "amber", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestAmberCliAndPackaging(unittest.TestCase):
    def test_pyproject_zero_dependencies_and_version_matches(self) -> None:
        py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(py["project"].get("dependencies", []), [])
        expected = py["project"]["version"]
        proc = _run_cli("--version")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(expected, proc.stdout + proc.stderr)

    def test_help_and_subcommand_help(self) -> None:
        proc = _run_cli("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for subcmd in ("pull", "graph", "verify", "init", "demo", "doctor"):
            self.assertIn(subcmd, proc.stdout)
            sub_help = _run_cli(subcmd, "--help")
            self.assertEqual(sub_help.returncode, 0, sub_help.stderr)

    def test_doctor_and_demo_json(self) -> None:
        doc = _run_cli("doctor", "--json")
        self.assertEqual(doc.returncode, 0, doc.stderr)
        doc_data = json.loads(doc.stdout)
        self.assertTrue(doc_data["ready"])

        demo = _run_cli("demo", "--json")
        self.assertEqual(demo.returncode, 0, demo.stderr)
        demo_data = json.loads(demo.stdout)
        self.assertTrue(demo_data["verified"])
        self.assertEqual(demo_data["fk_violations"], 0)
        self.assertGreater(demo_data["reduction_percent"], 90.0)

    def test_pull_graph_verify_init_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = pathlib.Path(tmp)
            db_path = tmp_dir / "staging.db"
            build_demo_database(db_path)

            # graph --json
            g = _run_cli("graph", "--db", str(db_path), "--json")
            self.assertEqual(g.returncode, 0, g.stderr)
            g_data = json.loads(g.stdout)
            self.assertEqual(g_data["table_count"], 8)

            # pull -> sql with schema & anonymize
            seed_sql = tmp_dir / "local_seed.sql"
            p = _run_cli(
                "pull",
                "--db",
                str(db_path),
                "--target",
                "orders.id = 42",
                "--anonymize",
                "--include-schema",
                "--out",
                str(seed_sql),
                "--json",
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            p_data = json.loads(p.stdout)
            self.assertEqual(p_data["table_counts"]["orders"], 1)
            self.assertTrue(seed_sql.is_file())

            # verify --json
            v = _run_cli("verify", str(seed_sql), "--json")
            self.assertEqual(v.returncode, 0, v.stderr)
            v_data = json.loads(v.stdout)
            self.assertTrue(v_data["ok"])
            self.assertEqual(v_data["fk_violation_count"], 0)

            # init respects --force
            i1 = _run_cli("init", str(tmp_dir))
            self.assertEqual(i1.returncode, 0, i1.stderr)
            self.assertTrue((tmp_dir / "amber.json").is_file())
            i2 = _run_cli("init", str(tmp_dir))
            self.assertNotEqual(i2.returncode, 0)
            i3 = _run_cli("init", str(tmp_dir), "--force")
            self.assertEqual(i3.returncode, 0, i3.stderr)

    def test_unknown_command_exits_nonzero(self) -> None:
        proc = _run_cli("nonexistent-command")
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
