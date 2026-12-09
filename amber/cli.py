"""Zero-dependency CLI for Amber."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Sequence

from . import __version__ as VERSION
from .config import load_config, write_default_config
from .demo import run_demo
from .exporter import (
    export_json,
    export_sql,
    export_sqlite,
    format_graph_mermaid,
    format_graph_text,
)
from .introspect import open_database
from .slicer import slice_database
from .integrity import verify_slice


def _cmd_pull(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.db).parent, args.config)

    if args.depth is not None:
        cfg.depth = args.depth
    if args.parents_only:
        cfg.parents_only = True
    if args.expand_ancestors:
        cfg.expand_ancestors = True
    if args.max_children is not None:
        cfg.max_children_per_table = args.max_children
    if args.max_rows is not None:
        cfg.max_total_rows = args.max_rows
    if args.infer_fks:
        cfg.infer_fks = True
    if args.include_table:
        cfg.include_tables = list(args.include_table)
    if args.exclude_table:
        cfg.exclude_tables = list(dict.fromkeys([*cfg.exclude_tables, *args.exclude_table]))
    if args.anonymize:
        cfg.anonymize = True
    if args.strict_anonymize:
        cfg.anonymize = True
        cfg.strict_anonymize = True
    if args.seed is not None:
        cfg.seed = args.seed
    if args.redact_column:
        cfg.redact_columns = list(dict.fromkeys([*cfg.redact_columns, *args.redact_column]))
    if args.keep_column:
        cfg.keep_columns = list(dict.fromkeys([*cfg.keep_columns, *args.keep_column]))
    if args.dialect is not None:
        cfg.dialect = args.dialect.lower()
    if args.include_schema:
        cfg.include_schema = True

    result = slice_database(args.db, args.target, config=cfg)

    fmt = args.format.lower()
    if fmt == "sqlite":
        if not args.out:
            raise ValueError("--out <PATH> is required when --format sqlite is used")
        dest = export_sqlite(result, args.out)
        summary = {
            "out": str(dest),
            "format": "sqlite",
            "total_rows": result.total_rows,
            "source_total_rows": result.source_total_rows,
            "table_counts": result.table_counts,
            "anonymization": result.anonymization.to_dict(),
            "warnings": result.warnings,
        }
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            print(
                f"Sliced {result.total_rows} rows (from {result.source_total_rows}) across "
                f"{len(result.table_counts)} tables -> {dest}"
            )
        return 0

    if fmt == "json":
        content = export_json(result, out_path=args.out)
        if args.out:
            if args.json:
                print(json.dumps({"out": str(args.out), "total_rows": result.total_rows, "table_counts": result.table_counts}, indent=2))
            else:
                print(f"Wrote JSON slice ({result.total_rows} rows) -> {args.out}")
        else:
            print(content, end="")
        return 0

    # Default: SQL output
    content = export_sql(
        result,
        dialect=cfg.dialect,
        include_schema=cfg.include_schema,
        out_path=args.out,
    )
    if args.out:
        if args.json:
            payload = {
                "out": str(args.out),
                "format": "sql",
                "dialect": cfg.dialect,
                "total_rows": result.total_rows,
                "source_total_rows": result.source_total_rows,
                "table_counts": result.table_counts,
                "deferred_updates": len(result.deferred_updates),
                "anonymization": result.anonymization.to_dict(),
                "warnings": result.warnings,
            }
            print(json.dumps(payload, indent=2))
        else:
            size_kb = len(content.encode("utf-8")) / 1024.0
            print(
                f"Sliced {result.total_rows} rows (from {result.source_total_rows}) across "
                f"{len(result.table_counts)} tables ({size_kb:.1f} KB) -> {args.out}"
            )
            for tname, cnt in result.table_counts.items():
                print(f"  {tname:<24} {cnt} row{'s' if cnt != 1 else ''}")
            if result.anonymization.enabled:
                print(
                    f"Anonymized {result.anonymization.values_anonymized} values across "
                    f"{len(result.anonymization.columns_anonymized)} columns"
                )
            for warn in result.warnings:
                print(f"Warning: {warn}", file=sys.stderr)
    else:
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, default=str))
        else:
            print(content, end="")
    return 0


def _cmd_graph(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.db).parent, args.config)
    infer = args.infer_fks or cfg.infer_fks
    conn, schema = open_database(args.db, infer_fks=infer, custom_fks=cfg.custom_fks)
    try:
        if args.json or args.format == "json":
            print(json.dumps(schema.to_dict(), indent=2))
        elif args.format == "mermaid":
            print(format_graph_mermaid(schema), end="")
        else:
            print(format_graph_text(schema), end="")
    finally:
        conn.close()
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    report = verify_slice(args.slice_file, schema_sql_path=args.schema)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        status = "OK" if report.ok else "FAILED"
        print(f"Verification {status}: {report.slice_path} ({report.total_rows} rows across {len(report.table_counts)} tables)")
        if report.error:
            print(f"Error: {report.error}", file=sys.stderr)
        for v in report.fk_violations:
            print(f"  FK violation in {v['table']} (rowid={v['rowid']}) -> {v['parent']}", file=sys.stderr)
    return 0 if report.ok else 1


def _cmd_init(args: argparse.Namespace) -> int:
    out_path = write_default_config(args.path, force=args.force)
    print(f"Created {out_path}")
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    summary = run_demo(out_path=args.out)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"amber v{VERSION} demo — slicing {summary['target']}")
        print(
            f"  Source DB:  {summary['source_total_rows']} rows\n"
            f"  Sliced DB:  {summary['sliced_total_rows']} rows ({summary['reduction_percent']}% smaller, {summary['sql_bytes']} bytes)\n"
            f"  Anonymized: {summary['anonymized_values']} values across {len(summary['anonymized_columns'])} PII columns\n"
            f"  Verified:   {'PASS (0 FK violations)' if summary['verified'] else 'FAIL'}"
        )
        print("  Tables included:")
        for tname, cnt in summary["table_counts"].items():
            print(f"    {tname:<18} {cnt}")
        if summary["out_path"]:
            print(f"  Wrote seed file: {summary['out_path']}")
    return 0 if summary["verified"] else 1


def _cmd_doctor(args: argparse.Namespace) -> int:
    info = {
        "amber_version": VERSION,
        "python_version": sys.version.split()[0],
        "python_ok": sys.version_info >= (3, 11),
        "sqlite_version": sqlite3.sqlite_version,
        "sqlite_ok": True,
        "ready": sys.version_info >= (3, 11),
    }
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print(f"amber {VERSION}")
        print(f"  Python: {info['python_version']} ({'ok' if info['python_ok'] else 'requires >= 3.11'})")
        print(f"  SQLite: {info['sqlite_version']} (ok)")
    return 0 if info["ready"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="amber",
        description="The one-row database slicer: pull minimal, referentially valid, anonymized slices from SQLite databases or SQL dumps.",
    )
    parser.add_argument("--version", action="version", version=f"amber {VERSION}")
    sub = parser.add_subparsers(dest="command")

    # pull
    p_pull = sub.add_parser("pull", help="Slice target row(s) and their connected FK graph.")
    p_pull.add_argument("--db", required=True, help="Path to source SQLite .db file or .sql dump.")
    p_pull.add_argument(
        "--target",
        required=True,
        action="append",
        help="Target row selector, e.g. \"orders.id = 88412\" (repeatable).",
    )
    p_pull.add_argument("-o", "--out", default=None, help="Output file path (prints to stdout if omitted).")
    p_pull.add_argument(
        "--format",
        choices=["sql", "sqlite", "json"],
        default="sql",
        help="Output format (default: sql).",
    )
    p_pull.add_argument(
        "--dialect",
        choices=["sqlite", "postgres", "mysql"],
        default=None,
        help="SQL dialect for --format sql (default: sqlite).",
    )
    p_pull.add_argument("--include-schema", action="store_true", help="Include CREATE TABLE DDL in SQL output.")
    p_pull.add_argument("--depth", type=int, default=None, help="Max forward child crawl depth (default: 2).")
    p_pull.add_argument("--parents-only", action="store_true", help="Only pull required parent rows (no child rows).")
    p_pull.add_argument(
        "--expand-ancestors",
        action="store_true",
        help="Also crawl children of pulled parent rows.",
    )
    p_pull.add_argument(
        "--max-children",
        type=int,
        default=None,
        help="Max child rows fetched per parent per table (default: 50).",
    )
    p_pull.add_argument("--max-rows", type=int, default=None, help="Global row cap for optional child rows (default: 5000).")
    p_pull.add_argument("--infer-fks", action="store_true", help="Infer missing foreign keys from *_id column names.")
    p_pull.add_argument("--include-table", action="append", default=[], help="Restrict child crawling to these tables (repeatable).")
    p_pull.add_argument("--exclude-table", action="append", default=[], help="Skip these tables during child crawling (repeatable).")
    p_pull.add_argument("--anonymize", action="store_true", help="Deterministically anonymize detected PII columns.")
    p_pull.add_argument("--strict-anonymize", action="store_true", help="Replace PII with deterministic [REDACTED_*] tags.")
    p_pull.add_argument("--seed", type=int, default=None, help="Deterministic RNG/HMAC seed for anonymization (default: 42).")
    p_pull.add_argument("--redact-column", action="append", default=[], help="Force anonymization on table.col or col (repeatable).")
    p_pull.add_argument("--keep-column", action="append", default=[], help="Exempt table.col or col from anonymization (repeatable).")
    p_pull.add_argument("--config", default=None, help="Path to amber.json config file.")
    p_pull.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary/output.")
    p_pull.set_defaults(func=_cmd_pull)

    # graph
    p_graph = sub.add_parser("graph", help="Inspect table schema and foreign-key relationships.")
    p_graph.add_argument("--db", required=True, help="Path to source SQLite .db file or .sql dump.")
    p_graph.add_argument("--infer-fks", action="store_true", help="Include inferred *_id foreign keys.")
    p_graph.add_argument(
        "--format",
        choices=["text", "mermaid", "json"],
        default="text",
        help="Output format (default: text).",
    )
    p_graph.add_argument("--config", default=None, help="Path to amber.json config file.")
    p_graph.add_argument("--json", action="store_true", help="Emit JSON graph output.")
    p_graph.set_defaults(func=_cmd_graph)

    # verify
    p_ver = sub.add_parser("verify", help="Verify referential integrity of a generated .sql or .db slice.")
    p_ver.add_argument("slice_file", help="Path to generated .sql or .db slice file.")
    p_ver.add_argument(
        "--schema",
        default=None,
        help="Optional source .db or schema .sql if slice_file omits CREATE TABLE statements.",
    )
    p_ver.add_argument("--json", action="store_true", help="Emit JSON verification report.")
    p_ver.set_defaults(func=_cmd_verify)

    # init
    p_init = sub.add_parser("init", help="Create a starter amber.json configuration file.")
    p_init.add_argument("path", nargs="?", default=".", help="Directory for amber.json (default: .).")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing amber.json.")
    p_init.set_defaults(func=_cmd_init)

    # demo
    p_demo = sub.add_parser("demo", help="Run a self-contained local demo (build DB -> slice -> anonymize -> verify).")
    p_demo.add_argument("-o", "--out", default=None, help="Optional path to save the demo SQL seed file.")
    p_demo.add_argument("--json", action="store_true", help="Emit JSON demo summary.")
    p_demo.set_defaults(func=_cmd_demo)

    # doctor
    p_doc = sub.add_parser("doctor", help="Check Python and SQLite runtime readiness.")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON diagnostics.")
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except (FileNotFoundError, FileExistsError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"amber error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
