"""Referential integrity verifier for generated Amber .sql and .db slices."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .sql_parser import load_sql_dump


@dataclass
class VerificationReport:
    """Result of verifying a generated SQL or SQLite slice."""

    slice_path: str
    slice_type: str  # sql or sqlite
    ok: bool
    table_counts: dict[str, int] = field(default_factory=dict)
    total_rows: int = 0
    fk_violations: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "slice_path": self.slice_path,
            "slice_type": self.slice_type,
            "ok": self.ok,
            "table_counts": dict(self.table_counts),
            "total_rows": self.total_rows,
            "fk_violation_count": len(self.fk_violations),
            "fk_violations": list(self.fk_violations),
        }
        if self.error:
            data["error"] = self.error
        return data


def _sqlite_quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _inspect_connection(conn: sqlite3.Connection, path_str: str, slice_type: str) -> VerificationReport:
    conn.execute("PRAGMA foreign_keys = ON")
    raw_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    violations = [
        {
            "table": str(v[0]),
            "rowid": v[1],
            "parent": str(v[2]),
            "fkid": int(v[3]),
        }
        for v in raw_violations
    ]

    tables = [
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    counts: dict[str, int] = {}
    for tname in tables:
        counts[tname] = int(conn.execute(f"SELECT COUNT(*) FROM {_sqlite_quote(tname)}").fetchone()[0])  # noqa: S608 - quoted identifier

    return VerificationReport(
        slice_path=path_str,
        slice_type=slice_type,
        ok=len(violations) == 0,
        table_counts=counts,
        total_rows=sum(counts.values()),
        fk_violations=violations,
    )


def verify_slice(
    slice_path: str | Path,
    *,
    schema_sql_path: str | Path | None = None,
) -> VerificationReport:
    """
    Verify a generated .sql or .db slice in an isolated SQLite engine with foreign_keys=ON.

    If slice_path is a data-only .sql file (without CREATE TABLE statements), pass
    schema_sql_path (or a source SQLite .db) to supply the table DDL before loading.
    """
    path = Path(slice_path)
    if not path.is_file():
        raise FileNotFoundError(f"Slice file not found: {slice_path}")

    is_sql = path.suffix.lower() in {".sql", ".dump"}
    if not is_sql:
        conn = sqlite3.connect(str(path))
        try:
            return _inspect_connection(conn, str(path), "sqlite")
        except sqlite3.Error as exc:
            return VerificationReport(
                slice_path=str(path),
                slice_type="sqlite",
                ok=False,
                error=str(exc),
            )
        finally:
            conn.close()

    prefix_sql = ""
    if schema_sql_path is not None:
        sp = Path(schema_sql_path)
        if not sp.is_file():
            raise FileNotFoundError(f"Schema source not found: {schema_sql_path}")
        if sp.suffix.lower() in {".sql", ".dump"}:
            prefix_sql = sp.read_text(encoding="utf-8", errors="replace") + "\n"
        else:
            src = sqlite3.connect(str(sp))
            try:
                ddls = src.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
                ).fetchall()
                prefix_sql = ";\n".join(str(d[0]).rstrip(";") for d in ddls) + ";\n"
            finally:
                src.close()

    combined = prefix_sql + path.read_text(encoding="utf-8", errors="replace")
    parsed = load_sql_dump(combined, source_label=str(path))
    try:
        report = _inspect_connection(parsed.connection, str(path), "sql")
        if parsed.warnings and report.total_rows == 0:
            report.ok = False
            report.error = "; ".join(parsed.warnings[:3])
        return report
    except sqlite3.Error as exc:
        return VerificationReport(
            slice_path=str(path),
            slice_type="sql",
            ok=False,
            error=str(exc),
        )
    finally:
        parsed.connection.close()
