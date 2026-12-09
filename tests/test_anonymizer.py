"""Unit tests for deterministic, FK-safe PII anonymization."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from amber.anonymizer import classify_column
from amber.demo import build_demo_database
from amber.models import SliceConfig
from amber.slicer import slice_database


class TestAnonymizer(unittest.TestCase):
    def test_deterministic_pii_scrubbing_and_fk_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)

            cfg = SliceConfig(depth=2, anonymize=True, seed=99)
            r1 = slice_database(str(db_path), ["orders.id = 42"], config=cfg)
            r2 = slice_database(str(db_path), ["orders.id = 42"], config=cfg)

            self.assertEqual(r1.rows, r2.rows)
            self.assertTrue(r1.anonymization.enabled)
            self.assertGreater(r1.anonymization.values_anonymized, 0)

            for u in r1.rows["users"]:
                self.assertTrue(u["email"].endswith("@example.test"))
                self.assertNotIn("company", u["email"])
                self.assertTrue(u["password_hash"].startswith("$amber$redacted$"))
                self.assertTrue(u["phone"].startswith("+1-555-"))
                self.assertNotIn("Real Person", u["full_name"])

            for p in r1.rows["payments"]:
                self.assertTrue(p["card_number"].startswith("4111-1111-1111-"))

            order = r1.rows["orders"][0]
            self.assertEqual(order["id"], 42)
            user_ids = {u["id"] for u in r1.rows["users"]}
            self.assertIn(order["user_id"], user_ids)

    def test_strict_anonymize_and_keep_redact_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "staging.db"
            build_demo_database(db_path)

            cfg = SliceConfig(
                depth=1,
                anonymize=True,
                strict_anonymize=True,
                seed=7,
                keep_columns=["users.phone"],
                redact_columns=["companies.name"],
            )
            res = slice_database(str(db_path), ["orders.id = 42"], config=cfg)
            user = res.rows["users"][0]
            self.assertTrue(user["email"].startswith("[REDACTED_EMAIL_"))
            self.assertTrue(user["phone"].startswith("+1-415-555-"))
            company = res.rows["companies"][0]
            self.assertTrue(company["name"].startswith("[REDACTED_CUSTOM_"))

    def test_all_pii_categories_null_preservation_unique_and_salt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "pii_all.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE profiles (
                    id INTEGER PRIMARY KEY,
                    first_name TEXT UNIQUE,
                    last_name TEXT UNIQUE,
                    full_name TEXT UNIQUE,
                    email TEXT UNIQUE,
                    ssn TEXT,
                    ip_address TEXT,
                    date_of_birth TEXT,
                    api_key TEXT,
                    billing_address TEXT,
                    contact_note TEXT,
                    nullable_email TEXT,
                    badge_code INTEGER
                );
                INSERT INTO profiles VALUES (
                    1, 'Alice', 'Smith', 'Alice Smith', 'alice@real.com',
                    '123-45-6789', '10.0.0.5', '1990-05-12',
                    'sk_live_1234567890abcdef', '123 Main St',
                    'ghp_1234567890abcdefghij123456', NULL, 999
                );
                """
            )
            conn.commit()
            conn.close()

            cfg = SliceConfig(anonymize=True, seed=42, redact_columns=["badge_code"])
            res1 = slice_database(str(db_path), ["profiles.id = 1"], config=cfg)
            row1 = res1.rows["profiles"][0]
            self.assertIsNone(row1["nullable_email"])
            self.assertIn("_", row1["first_name"])  # unique suffix
            self.assertIn("_", row1["last_name"])
            self.assertIn("(", row1["full_name"])
            self.assertTrue(row1["ssn"].startswith("900-"))
            self.assertTrue(row1["ip_address"].startswith("198.51.100."))
            self.assertRegex(row1["date_of_birth"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertTrue(row1["api_key"].startswith("amber_redacted_"))
            self.assertTrue(row1["contact_note"].startswith("amber_redacted_"))
            self.assertIsInstance(row1["badge_code"], int)
            self.assertNotEqual(row1["badge_code"], 999)

            # Env var AMBER_ANON_SALT changes deterministic output
            with mock.patch.dict(os.environ, {"AMBER_ANON_SALT": "custom-env-salt"}):
                res2 = slice_database(str(db_path), ["profiles.id = 1"], config=cfg)
                self.assertNotEqual(res2.rows["profiles"][0]["email"], row1["email"])

    def test_classify_column_avoids_false_positives(self) -> None:
        self.assertIsNone(classify_column("products", "name", ["Desk Lamp"]))
        self.assertEqual(classify_column("users", "name", ["Alice"]), "full_name")
        self.assertEqual(classify_column("events", "payload", ["user@domain.com"]), "email")
        self.assertEqual(classify_column("users", "birthDate", ["1990-01-01"]), "dob")


if __name__ == "__main__":
    unittest.main()
