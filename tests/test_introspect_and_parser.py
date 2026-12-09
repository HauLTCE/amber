"""Unit tests for SQLite introspection, SQL dump parsing, and implicit FK inference."""

from __future__ import annotations

import sqlite3
import tempfile
import textwrap
import unittest
from pathlib import Path

from amber.introspect import introspect_sqlite, open_database, topological_table_order
from amber.models import ForeignKeySpec
from amber.sql_parser import load_sql_dump


class TestSqlDumpParser(unittest.TestCase):
    def test_postgres_dump_with_alter_fk_and_copy_stdin(self) -> None:
        pg_dump = textwrap.dedent("""
        -- PostgreSQL database dump
        /* Multi-line
           block comment */
        CREATE TABLE public.companies (
            id integer NOT NULL,
            name character varying(120) NOT NULL,
            active boolean DEFAULT true,
            PRIMARY KEY (id)
        );

        CREATE TABLE public.users (
            id integer PRIMARY KEY,
            company_id integer NOT NULL,
            email text UNIQUE NOT NULL,
            created_at timestamp without time zone
        );

        ALTER TABLE ONLY public.users
            ADD CONSTRAINT users_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE CASCADE;

        COPY public.companies (id, name, active) FROM stdin;
        1\tNorthstar Labs\ttrue
        2\tRedwood Systems\tfalse
        \\.

        COPY public.users (id, company_id, email, created_at) FROM stdin;
        10\t1\talice@northstar.dev\t2026-12-01 00:00:00
        11\t2\tbob@redwood.dev\t\\N
        \\.
        """)
        parsed = load_sql_dump(pg_dump, source_label="pg.sql")
        try:
            self.assertIn("companies", parsed.schema.tables)
            self.assertIn("users", parsed.schema.tables)
            self.assertEqual(parsed.schema.tables["companies"].row_count, 2)
            self.assertEqual(parsed.schema.tables["users"].row_count, 2)
            fks = parsed.schema.outgoing_fks("users")
            self.assertEqual(len(fks), 1)
            self.assertEqual(fks[0].to_table, "companies")
            self.assertEqual(fks[0].from_cols, ("company_id",))
            self.assertEqual(fks[0].on_delete, "CASCADE")
            row11 = parsed.connection.execute("SELECT created_at FROM users WHERE id = 11").fetchone()
            self.assertIsNone(row11[0])
            d = parsed.schema.to_dict()
            self.assertEqual(d["table_count"], 2)
            self.assertEqual(d["foreign_key_count"], 1)
        finally:
            parsed.connection.close()

    def test_mysql_dump_with_backticks_blobs_and_multi_row_insert(self) -> None:
        mysql_dump = """
        # MySQL dump
        CREATE TABLE `accounts` (
          `id` int NOT NULL AUTO_INCREMENT,
          `name` varchar(100) NOT NULL,
          PRIMARY KEY (`id`)
        );
        CREATE TABLE `invoices` (
          `id` int NOT NULL,
          `account_id` int NOT NULL,
          `note` text,
          `raw_hash` blob,
          PRIMARY KEY (`id`),
          KEY `idx_acct` (`account_id`),
          CONSTRAINT `fk_acct` FOREIGN KEY (`account_id`) REFERENCES `accounts` (`id`)
        );
        INSERT INTO `accounts` (`id`, `name`) VALUES (1, 'Acme'), (2, 'Globex');
        INSERT INTO `invoices` (`id`, `account_id`, `note`, `raw_hash`) VALUES
          (100, 1, 'It\\'s paid', X'DEADBEEF'),
          (101, 2, NULL, NULL);
        """
        parsed = load_sql_dump(mysql_dump, source_label="mysql.sql")
        try:
            self.assertEqual(parsed.schema.tables["accounts"].row_count, 2)
            self.assertEqual(parsed.schema.tables["invoices"].row_count, 2)
            row = parsed.connection.execute("SELECT note, raw_hash FROM invoices WHERE id = 100").fetchone()
            self.assertEqual(row[0], "It's paid")
            self.assertEqual(row[1], bytes.fromhex("DEADBEEF"))
            self.assertEqual(parsed.schema.outgoing_fks("invoices")[0].to_table, "accounts")
        finally:
            parsed.connection.close()


class TestIntrospectionAndInference(unittest.TestCase):
    def test_implicit_fk_inference_and_custom_fks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "no_fks.db"
            conn = sqlite3.connect(str(db))
            conn.executescript(
                """
                CREATE TABLE companies (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, company_id INTEGER, manager_id INTEGER, name TEXT);
                CREATE TABLE tickets (id INTEGER PRIMARY KEY, reporter_ref INTEGER, title TEXT);
                """
            )
            conn.commit()
            conn.close()

            conn, schema = open_database(
                db,
                infer_fks=True,
                custom_fks=[
                    ForeignKeySpec(
                        from_table="tickets",
                        from_cols=("reporter_ref",),
                        to_table="users",
                        to_cols=("id",),
                        inferred=True,
                    ),
                    ForeignKeySpec(
                        from_table="missing_tbl",
                        from_cols=("x",),
                        to_table="users",
                        to_cols=("id",),
                        inferred=True,
                    ),
                ],
            )
            try:
                user_fks = {(fk.from_cols, fk.to_table) for fk in schema.outgoing_fks("users")}
                self.assertIn((("company_id",), "companies"), user_fks)
                self.assertIn((("manager_id",), "users"), user_fks)

                ticket_fks = {(fk.from_cols, fk.to_table) for fk in schema.outgoing_fks("tickets")}
                self.assertIn((("reporter_ref",), "users"), ticket_fks)
                self.assertTrue(any("missing_tbl" in w for w in schema.warnings))

                order, cycles = topological_table_order(schema)
                self.assertEqual(cycles, [])
                self.assertLess(order.index("companies"), order.index("users"))
                self.assertLess(order.index("users"), order.index("tickets"))
            finally:
                conn.close()

    def test_composite_pk_and_omitted_ref_col_introspection(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            """
            CREATE TABLE tenants (tenant_id INT, code TEXT, PRIMARY KEY (tenant_id, code));
            CREATE TABLE records (
                id INT PRIMARY KEY,
                tenant_id INT,
                tenant_code TEXT,
                FOREIGN KEY (tenant_id, tenant_code) REFERENCES tenants(tenant_id, code)
            );
            CREATE TABLE parents (id INT PRIMARY KEY);
            CREATE TABLE children (id INT PRIMARY KEY, parent_id INT REFERENCES parents);
            """
        )
        schema = introspect_sqlite(conn)
        conn.close()
        self.assertEqual(schema.tables["tenants"].primary_key, ["tenant_id", "code"])
        fks = schema.outgoing_fks("records")
        self.assertEqual(len(fks), 1)
        self.assertEqual(fks[0].from_cols, ("tenant_id", "tenant_code"))
        self.assertEqual(fks[0].to_cols, ("tenant_id", "code"))
        child_fks = schema.outgoing_fks("children")
        self.assertEqual(child_fks[0].to_cols, ("id",))


if __name__ == "__main__":
    unittest.main()
