"""Self-contained end-to-end demo for Amber."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from .exporter import export_sql
from .models import SliceConfig
from .slicer import slice_database
from .integrity import verify_slice


def build_demo_database(db_path: Path) -> None:
    """Create a realistic multi-table SaaS + e-commerce SQLite database (~420 rows)."""
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(
            """
            CREATE TABLE plans (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                monthly_price REAL NOT NULL
            );

            CREATE TABLE subscriptions (
                id INTEGER PRIMARY KEY,
                plan_id INTEGER NOT NULL REFERENCES plans(id),
                status TEXT NOT NULL,
                billing_email TEXT NOT NULL
            );

            CREATE TABLE companies (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                subscription_id INTEGER NOT NULL REFERENCES subscriptions(id)
            );

            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                company_id INTEGER NOT NULL REFERENCES companies(id),
                manager_id INTEGER REFERENCES users(id),
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL,
                password_hash TEXT NOT NULL
            );

            CREATE TABLE products (
                id INTEGER PRIMARY KEY,
                sku TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                unit_price REAL NOT NULL
            );

            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                status TEXT NOT NULL,
                total_amount REAL NOT NULL,
                shipping_address TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE order_items (
                order_id INTEGER NOT NULL REFERENCES orders(id),
                line_no INTEGER NOT NULL,
                product_id INTEGER NOT NULL REFERENCES products(id),
                quantity INTEGER NOT NULL,
                unit_price REAL NOT NULL,
                PRIMARY KEY (order_id, line_no)
            );

            CREATE TABLE payments (
                id INTEGER PRIMARY KEY,
                order_id INTEGER NOT NULL REFERENCES orders(id),
                amount REAL NOT NULL,
                card_number TEXT NOT NULL,
                status TEXT NOT NULL
            );
            """
        )

        # 3 plans
        conn.executemany(
            "INSERT INTO plans (id, name, monthly_price) VALUES (?, ?, ?)",
            [(1, "Starter", 29.0), (2, "Growth", 99.0), (3, "Enterprise", 299.0)],
        )

        # 10 subscriptions & 10 companies
        for i in range(1, 11):
            conn.execute(
                "INSERT INTO subscriptions (id, plan_id, status, billing_email) VALUES (?, ?, ?, ?)",
                (i, ((i - 1) % 3) + 1, "active", f"billing{i}@company{i}.com"),
            )
            conn.execute(
                "INSERT INTO companies (id, name, subscription_id) VALUES (?, ?, ?)",
                (i, f"Company {i} Inc", i),
            )

        # 40 users (4 per company, with manager hierarchy)
        uid = 1
        for cid in range(1, 11):
            lead_id = uid
            for offset in range(4):
                mgr = None if offset == 0 else lead_id
                conn.execute(
                    "INSERT INTO users (id, company_id, manager_id, full_name, email, phone, password_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        uid,
                        cid,
                        mgr,
                        f"Real Person {uid}",
                        f"person{uid}@company{cid}.com",
                        f"+1-415-555-{1000 + uid:04d}",
                        f"$2b$12$realpasswordhashvalue{uid:04d}",
                    ),
                )
                uid += 1

        # 25 products
        for pid in range(1, 26):
            conn.execute(
                "INSERT INTO products (id, sku, title, unit_price) VALUES (?, ?, ?, ?)",
                (pid, f"SKU-{pid:04d}", f"Hardware Item {pid}", round(19.5 + pid * 4.25, 2)),
            )

        # 80 orders, 160 order_items, 80 payments
        for oid in range(1, 81):
            user_id = ((oid - 1) % 40) + 1
            p1 = ((oid - 1) % 25) + 1
            p2 = (oid % 25) + 1
            price1 = round(19.5 + p1 * 4.25, 2)
            price2 = round(19.5 + p2 * 4.25, 2)
            total = round(price1 + price2 * 2, 2)
            conn.execute(
                "INSERT INTO orders (id, user_id, status, total_amount, shipping_address, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    oid,
                    user_id,
                    "failed" if oid == 42 else "paid",
                    total,
                    f"{100 + oid} Real Customer St, Suite {oid}",
                    f"2026-12-0{(oid % 8) + 1}T10:15:00Z",
                ),
            )
            conn.execute(
                "INSERT INTO order_items (order_id, line_no, product_id, quantity, unit_price) VALUES (?, ?, ?, ?, ?)",
                (oid, 1, p1, 1, price1),
            )
            conn.execute(
                "INSERT INTO order_items (order_id, line_no, product_id, quantity, unit_price) VALUES (?, ?, ?, ?, ?)",
                (oid, 2, p2, 2, price2),
            )
            conn.execute(
                "INSERT INTO payments (id, order_id, amount, card_number, status) VALUES (?, ?, ?, ?, ?)",
                (
                    oid,
                    oid,
                    total,
                    f"4532-8910-2234-{1000 + oid:04d}",
                    "declined" if oid == 42 else "captured",
                ),
            )

        conn.commit()
    finally:
        conn.close()


def run_demo(*, out_path: str | Path | None = None) -> dict[str, Any]:
    """Run a self-contained demo: build DB, slice orders.id = 42, anonymize, export SQL, verify."""
    with tempfile.TemporaryDirectory(prefix="amber_demo_") as tmp:
        tmp_dir = Path(tmp)
        db_path = tmp_dir / "staging_demo.db"
        build_demo_database(db_path)

        cfg = SliceConfig(
            depth=2,
            anonymize=True,
            seed=42,
            dialect="sqlite",
            include_schema=True,
        )
        slice_res = slice_database(str(db_path), ["orders.id = 42"], config=cfg)

        sql_dest = Path(out_path) if out_path is not None else (tmp_dir / "local_seed.sql")
        sql_text = export_sql(slice_res, dialect="sqlite", include_schema=True, out_path=sql_dest)
        verify_report = verify_slice(sql_dest)

        return {
            "target": "orders.id = 42",
            "source_total_rows": slice_res.source_total_rows,
            "sliced_total_rows": slice_res.total_rows,
            "reduction_percent": round(
                (1.0 - slice_res.total_rows / max(1, slice_res.source_total_rows)) * 100.0, 2
            ),
            "table_counts": slice_res.table_counts,
            "anonymized_columns": slice_res.anonymization.columns_anonymized,
            "anonymized_values": slice_res.anonymization.values_anonymized,
            "sql_bytes": len(sql_text.encode("utf-8")),
            "verified": verify_report.ok,
            "fk_violations": len(verify_report.fk_violations),
            "out_path": str(out_path) if out_path is not None else None,
        }
