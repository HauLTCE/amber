"""Pure-Python SQL dump parser supporting SQLite, PostgreSQL, and MySQL dumps."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .models import ColumnSpec, ForeignKeySpec, SchemaGraph, TableSpec


@dataclass
class ParsedSqlDump:
    """In-memory representation of a parsed SQL dump loaded into SQLite."""

    connection: sqlite3.Connection
    schema: SchemaGraph
    statements_parsed: int = 0
    warnings: list[str] = field(default_factory=list)


def strip_identifier_quotes(ident: str) -> str:
    """Normalize SQL identifiers, stripping schema prefix and quotes (\"...\", `...`, [...])."""
    text = ident.strip()
    if "." in text:
        parts = _split_outside_quotes(text, ".")
        text = parts[-1].strip()
    if len(text) >= 2 and (
        (text[0] == '"' and text[-1] == '"')
        or (text[0] == "`" and text[-1] == "`")
        or (text[0] == "[" and text[-1] == "]")
    ):
        inner = text[1:-1]
        if text[0] == '"':
            inner = inner.replace('""', '"')
        elif text[0] == "`":
            inner = inner.replace("``", "`")
        return inner
    return text


def _split_outside_quotes(text: str, delimiter: str = ",") -> list[str]:
    """Split text on delimiter while respecting quotes and nested parentheses."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            buf.append(ch)
            if ch == "\\" and in_quote == "'" and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == in_quote:
                if i + 1 < n and text[i + 1] == in_quote:
                    buf.append(text[i + 1])
                    i += 2
                    continue
                in_quote = None
            i += 1
            continue

        if ch in {"'", '"', "`"}:
            in_quote = ch
            buf.append(ch)
        elif ch == "[":
            depth += 1
            buf.append(ch)
        elif ch == "]":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == delimiter and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_sql_statements(sql_text: str) -> list[str]:
    """Split a SQL script into individual statements, stripping comments and keeping PG COPY blocks."""
    statements: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    i = 0
    n = len(sql_text)

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""

        if in_quote:
            buf.append(ch)
            if ch == "\\" and in_quote == "'" and i + 1 < n:
                buf.append(nxt)
                i += 2
                continue
            if ch == in_quote:
                if nxt == in_quote:
                    buf.append(nxt)
                    i += 2
                    continue
                in_quote = None
            i += 1
            continue

        # Line comment: -- ... or # ... (MySQL)
        if (ch == "-" and nxt == "-") or (ch == "#" and (i == 0 or sql_text[i - 1] in "\n\r\t ")):
            nl = sql_text.find("\n", i)
            if nl == -1:
                break
            buf.append("\n")
            i = nl + 1
            continue

        # Block comment: /* ... */
        if ch == "/" and nxt == "*":
            end = sql_text.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            continue

        if ch in {"'", '"', "`"}:
            in_quote = ch
            buf.append(ch)
            i += 1
            continue

        if ch == ";":
            stmt = "".join(buf).strip()
            buf = []
            if stmt:
                # Detect PostgreSQL COPY ... FROM stdin; followed by tab-separated lines until \.
                if re.match(r"^COPY\s+.+\s+FROM\s+stdin$", stmt, flags=re.IGNORECASE | re.DOTALL):
                    # Advance past newline
                    j = i + 1
                    while j < n and sql_text[j] in " \t\r":
                        j += 1
                    if j < n and sql_text[j] == "\n":
                        j += 1
                    end_marker = re.search(r"(?m)^[ \t]*\\\.[\r]?$", sql_text[j:])
                    if end_marker:
                        copy_data = sql_text[j : j + end_marker.start()]
                        statements.append(stmt + ";\n" + copy_data)
                        i = j + end_marker.end()
                        continue
                statements.append(stmt)
            i += 1
            continue

        buf.append(ch)
        i += 1

    rem = "".join(buf).strip()
    if rem:
        statements.append(rem)
    return statements


def _parse_sql_literal(token: str) -> Any:
    """Parse a single SQL value literal into a Python value."""
    s = token.strip()
    if not s or s.upper() == "NULL":
        return None
    low = s.lower()
    if low == "true":
        return 1
    if low == "false":
        return 0
    # Strip PostgreSQL type cast suffix like '2026-01-01'::timestamp
    if "::" in s and s.startswith("'"):
        idx = _find_closing_single_quote(s)
        if idx != -1:
            s = s[: idx + 1]
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        inner = s[1:-1]
        inner = inner.replace("''", "'")
        inner = inner.replace("\\'", "'").replace("\\n", "\n").replace("\\r", "\r").replace("\\t", "\t").replace("\\\\", "\\")
        return inner
    if s.startswith(("X'", "x'")) and s.endswith("'"):
        try:
            return bytes.fromhex(s[2:-1])
        except ValueError:
            return s
    try:
        if "." in s or "e" in low:
            return float(s)
        return int(s)
    except ValueError:
        return s


def _find_closing_single_quote(text: str) -> int:
    i = 1
    n = len(text)
    while i < n:
        if text[i] == "\\" and i + 1 < n:
            i += 2
            continue
        if text[i] == "'":
            if i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            return i
        i += 1
    return -1


def _extract_balanced_parens(text: str, open_pos: int) -> tuple[str, int]:
    """Return (inner_content, close_pos) for the balanced (...) starting at open_pos."""
    depth = 0
    in_quote: str | None = None
    i = open_pos
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote:
            if ch == "\\" and in_quote == "'" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                if i + 1 < n and text[i + 1] == in_quote:
                    i += 2
                    continue
                in_quote = None
            i += 1
            continue
        if ch in {"'", '"', "`"}:
            in_quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_pos + 1 : i], i
        i += 1
    return text[open_pos + 1 :], n - 1


def _parse_col_list(raw: str) -> tuple[str, ...]:
    cols: list[str] = []
    for part in _split_outside_quotes(raw, ","):
        tok = part.strip()
        if not tok:
            continue
        # Remove ASC/DESC or MySQL length suffix like col(255)
        tok = re.sub(r"\s+(?:ASC|DESC)$", "", tok, flags=re.IGNORECASE)
        tok = re.sub(r"\(\d+\)$", "", tok)
        cols.append(strip_identifier_quotes(tok))
    return tuple(cols)


_CREATE_TABLE_RE = re.compile(
    r"^CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([^\s(]+)\s*\(",
    re.IGNORECASE,
)

_ALTER_FK_RE = re.compile(
    r"^ALTER\s+TABLE\s+(?:ONLY\s+)?([^\s]+)\s+ADD\s+(?:CONSTRAINT\s+[^\s]+\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+([^\s(]+)\s*\(([^)]+)\)",
    re.IGNORECASE | re.DOTALL,
)

_INSERT_RE = re.compile(
    r"^INSERT\s+(?:OR\s+\w+\s+|IGNORE\s+)?INTO\s+([^\s(]+)\s*(?:\(([^)]*)\))?\s*VALUES\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)

_COPY_RE = re.compile(
    r"^COPY\s+([^\s(]+)\s*(?:\(([^)]*)\))?\s*FROM\s+stdin;\n(.*)$",
    re.IGNORECASE | re.DOTALL,
)

_INLINE_REF_RE = re.compile(
    r"\bREFERENCES\s+([^\s(]+)\s*(?:\(([^)]+)\))?",
    re.IGNORECASE,
)

_TABLE_FK_RE = re.compile(
    r"^(?:CONSTRAINT\s+[^\s]+\s+)?FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+([^\s(]+)\s*(?:\(([^)]+)\))?",
    re.IGNORECASE | re.DOTALL,
)

_TABLE_PK_RE = re.compile(
    r"^(?:CONSTRAINT\s+[^\s]+\s+)?PRIMARY\s+KEY\s*\(([^)]+)\)",
    re.IGNORECASE,
)

_TABLE_UNIQUE_RE = re.compile(
    r"^(?:CONSTRAINT\s+[^\s]+\s+)?UNIQUE(?:\s+(?:KEY|INDEX))?(?:\s+[^\s(]+)?\s*\(([^)]+)\)",
    re.IGNORECASE,
)

_ON_DELETE_RE = re.compile(r"\bON\s+DELETE\s+(CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION)", re.IGNORECASE)


def _sqlite_quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _normalize_sqlite_type(raw_type: str) -> str:
    up = raw_type.upper().strip()
    if any(k in up for k in ("INT", "SERIAL", "BIGINT", "SMALLINT", "TINYINT")):
        return "INTEGER"
    if any(k in up for k in ("BOOL",)):
        return "INTEGER"
    if any(k in up for k in ("REAL", "FLOA", "DOUB", "DEC", "NUM", "MONEY")):
        return "REAL"
    if any(k in up for k in ("BLOB", "BYTEA", "BINARY")):
        return "BLOB"
    return "TEXT"


def _parse_create_table(stmt: str) -> TableSpec | None:
    m = _CREATE_TABLE_RE.match(stmt)
    if not m:
        return None
    table_name = strip_identifier_quotes(m.group(1))
    open_idx = stmt.find("(", m.end() - 1)
    if open_idx == -1:
        return None
    body, _ = _extract_balanced_parens(stmt, open_idx)
    entries = _split_outside_quotes(body, ",")

    columns: list[ColumnSpec] = []
    table_pks: list[str] = []
    unique_cols: set[str] = set()
    fks: list[ForeignKeySpec] = []

    for entry in entries:
        e = entry.strip()
        if not e:
            continue

        # Table-level PRIMARY KEY
        m_pk = _TABLE_PK_RE.match(e)
        if m_pk:
            table_pks = list(_parse_col_list(m_pk.group(1)))
            continue

        # Table-level FOREIGN KEY
        m_fk = _TABLE_FK_RE.match(e)
        if m_fk:
            from_cols = _parse_col_list(m_fk.group(1))
            to_table = strip_identifier_quotes(m_fk.group(2))
            to_cols = _parse_col_list(m_fk.group(3)) if m_fk.group(3) else ("id",)
            m_del = _ON_DELETE_RE.search(e)
            on_delete = m_del.group(1).upper() if m_del else "NO ACTION"
            fks.append(
                ForeignKeySpec(
                    from_table=table_name,
                    from_cols=from_cols,
                    to_table=to_table,
                    to_cols=to_cols,
                    on_delete=on_delete,
                )
            )
            continue

        # Table-level UNIQUE
        m_uq = _TABLE_UNIQUE_RE.match(e)
        if m_uq:
            ucols = _parse_col_list(m_uq.group(1))
            if len(ucols) == 1:
                unique_cols.add(ucols[0].lower())
            continue

        # Skip MySQL INDEX / KEY / CHECK / CONSTRAINT-only lines
        if re.match(r"^(?:KEY|INDEX|FULLTEXT|SPATIAL|CHECK|CONSTRAINT)\b", e, flags=re.IGNORECASE):
            continue

        # Column definition: <name> <type...> [constraints...]
        col_match = re.match(r'^("(?:[^"]|"")+"|`(?:[^`]|``)+`|\[[^\]]+\]|[^\s]+)\s*(.*)$', e, flags=re.DOTALL)
        if not col_match:
            continue
        col_name = strip_identifier_quotes(col_match.group(1))
        rest = col_match.group(2).strip()

        # Extract type token (may include precision e.g. VARCHAR(255) or DOUBLE PRECISION)
        type_match = re.match(
            r"^([A-Za-z_][A-Za-z0-9_]*(?:\s+PRECISION|\s+VARYING|\s+WITHOUT\s+TIME\s+ZONE|\s+WITH\s+TIME\s+ZONE)?(?:\s*\([^)]*\))?)",
            rest,
            flags=re.IGNORECASE,
        )
        raw_type = type_match.group(1).strip() if type_match else "TEXT"
        upper_rest = rest.upper()
        is_pk = bool(re.search(r"\bPRIMARY\s+KEY\b", upper_rest))
        is_not_null = bool(re.search(r"\bNOT\s+NULL\b", upper_rest)) or is_pk
        is_unique = bool(re.search(r"\bUNIQUE\b", upper_rest))

        if is_pk and col_name not in table_pks:
            table_pks.append(col_name)

        # Inline REFERENCES
        m_ref = _INLINE_REF_RE.search(rest)
        if m_ref:
            to_table = strip_identifier_quotes(m_ref.group(1))
            to_cols = _parse_col_list(m_ref.group(2)) if m_ref.group(2) else ("id",)
            m_del = _ON_DELETE_RE.search(rest)
            on_delete = m_del.group(1).upper() if m_del else "NO ACTION"
            fks.append(
                ForeignKeySpec(
                    from_table=table_name,
                    from_cols=(col_name,),
                    to_table=to_table,
                    to_cols=to_cols,
                    on_delete=on_delete,
                )
            )

        columns.append(
            ColumnSpec(
                name=col_name,
                col_type=raw_type,
                nullable=not is_not_null,
                primary_key=is_pk,
                unique=is_unique,
            )
        )

    # Apply table-level PK and UNIQUE flags onto ColumnSpecs
    pk_pos_map = {c.lower(): idx + 1 for idx, c in enumerate(table_pks)}
    for col in columns:
        pos = pk_pos_map.get(col.name.lower(), 0)
        if pos:
            col.primary_key = True
            col.pk_position = pos
            col.nullable = False
        if col.name.lower() in unique_cols:
            col.unique = True

    return TableSpec(
        name=table_name,
        columns=columns,
        primary_key=table_pks,
        foreign_keys=fks,
        ddl=stmt,
    )


def _parse_values_tuples(values_sql: str) -> list[list[Any]]:
    """Parse one or more (...), (...) tuples from an INSERT ... VALUES clause."""
    rows: list[list[Any]] = []
    i = 0
    n = len(values_sql)
    while i < n:
        if values_sql[i] == "(":
            inner, close_pos = _extract_balanced_parens(values_sql, i)
            raw_vals = _split_outside_quotes(inner, ",")
            rows.append([_parse_sql_literal(v) for v in raw_vals])
            i = close_pos + 1
        else:
            i += 1
    return rows


def _unescape_pg_copy_field(raw: str) -> Any:
    if raw == r"\N":
        return None
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            mapping = {"t": "\t", "n": "\n", "r": "\r", "\\": "\\", "b": "\b", "f": "\f"}
            out.append(mapping.get(nxt, nxt))
            i += 2
        else:
            out.append(raw[i])
            i += 1
    return "".join(out)


def _build_clean_sqlite_ddl(tspec: TableSpec) -> str:
    """Build a portable SQLite CREATE TABLE statement from TableSpec."""
    col_defs: list[str] = []
    for col in tspec.columns:
        parts = [_sqlite_quote(col.name), _normalize_sqlite_type(col.col_type)]
        if not col.nullable:
            parts.append("NOT NULL")
        if col.unique and not col.primary_key:
            parts.append("UNIQUE")
        col_defs.append(" ".join(parts))
    if tspec.primary_key:
        pk_cols = ", ".join(_sqlite_quote(c) for c in tspec.primary_key)
        col_defs.append(f"PRIMARY KEY ({pk_cols})")
    for fk in tspec.foreign_keys:
        if fk.inferred:
            continue
        fc = ", ".join(_sqlite_quote(c) for c in fk.from_cols)
        tc = ", ".join(_sqlite_quote(c) for c in fk.to_cols)
        col_defs.append(f"FOREIGN KEY ({fc}) REFERENCES {_sqlite_quote(fk.to_table)} ({tc})")
    return f"CREATE TABLE {_sqlite_quote(tspec.name)} (\n  " + ",\n  ".join(col_defs) + "\n)"


def load_sql_dump(sql_text: str, source_label: str = "<sql_dump>") -> ParsedSqlDump:
    """Parse a SQLite/PostgreSQL/MySQL dump and load it into an in-memory SQLite connection."""
    statements = _split_sql_statements(sql_text)
    tables: dict[str, TableSpec] = {}
    deferred_inserts: list[tuple[str, list[str] | None, list[list[Any]]]] = []
    deferred_updates: list[tuple[str, list[tuple[str, Any]], list[tuple[str, Any]]]] = []
    warnings: list[str] = []

    for stmt in statements:
        # 1. CREATE TABLE
        if re.match(r"^CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\b", stmt, flags=re.IGNORECASE):
            tspec = _parse_create_table(stmt)
            if tspec:
                tables[tspec.name] = tspec
            continue

        # 2. ALTER TABLE ... ADD FOREIGN KEY
        m_alt = _ALTER_FK_RE.match(stmt)
        if m_alt:
            from_table = strip_identifier_quotes(m_alt.group(1))
            from_cols = _parse_col_list(m_alt.group(2))
            to_table = strip_identifier_quotes(m_alt.group(3))
            to_cols = _parse_col_list(m_alt.group(4))
            m_del = _ON_DELETE_RE.search(stmt)
            on_delete = m_del.group(1).upper() if m_del else "NO ACTION"
            target_tspec = tables.get(from_table)
            if target_tspec is None:
                for k, v in tables.items():
                    if k.lower() == from_table.lower():
                        target_tspec = v
                        from_table = k
                        break
            if target_tspec is not None:
                fk = ForeignKeySpec(
                    from_table=from_table,
                    from_cols=from_cols,
                    to_table=to_table,
                    to_cols=to_cols,
                    on_delete=on_delete,
                )
                if fk not in target_tspec.foreign_keys:
                    target_tspec.foreign_keys.append(fk)
            continue

        # 3. INSERT INTO ... VALUES (...)
        m_ins = _INSERT_RE.match(stmt)
        if m_ins:
            tname = strip_identifier_quotes(m_ins.group(1))
            cols = list(_parse_col_list(m_ins.group(2))) if m_ins.group(2) else None
            vals = _parse_values_tuples(m_ins.group(3))
            if vals:
                deferred_inserts.append((tname, cols, vals))
            continue

        # 4. PostgreSQL COPY ... FROM stdin
        m_copy = _COPY_RE.match(stmt)
        if m_copy:
            tname = strip_identifier_quotes(m_copy.group(1))
            cols = list(_parse_col_list(m_copy.group(2))) if m_copy.group(2) else None
            body = m_copy.group(3)
            rows: list[list[Any]] = []
            for line in body.splitlines():
                if not line:
                    continue
                rows.append([_unescape_pg_copy_field(f) for f in line.split("\t")])
            if rows:
                deferred_inserts.append((tname, cols, rows))
            continue

        # 5. Simple UPDATE table SET col = val WHERE col = val (e.g. deferred cycle updates)
        m_upd = re.match(r"^UPDATE\s+([^\s]+)\s+SET\s+(.+?)\s+WHERE\s+(.+)$", stmt, flags=re.IGNORECASE | re.DOTALL)
        if m_upd:
            tname = strip_identifier_quotes(m_upd.group(1))
            set_pairs: list[tuple[str, Any]] = []
            for item in _split_outside_quotes(m_upd.group(2), ","):
                if "=" in item:
                    k, v = item.split("=", 1)
                    set_pairs.append((strip_identifier_quotes(k), _parse_sql_literal(v)))
            where_pairs: list[tuple[str, Any]] = []
            for item in re.split(r"\s+AND\s+(?=(?:[^']*'[^']*')*[^']*$)", m_upd.group(3), flags=re.IGNORECASE):
                if "=" in item:
                    k, v = item.split("=", 1)
                    where_pairs.append((strip_identifier_quotes(k), _parse_sql_literal(v)))
            if set_pairs and where_pairs:
                deferred_updates.append((tname, set_pairs, where_pairs))
            continue

    # Normalize FK target table names to match canonical casing in tables dict
    lower_to_canon = {k.lower(): k for k in tables}
    for tspec in tables.values():
        norm_fks: list[ForeignKeySpec] = []
        for fk in tspec.foreign_keys:
            canon_to = lower_to_canon.get(fk.to_table.lower(), fk.to_table)
            norm_fks.append(
                ForeignKeySpec(
                    from_table=tspec.name,
                    from_cols=fk.from_cols,
                    to_table=canon_to,
                    to_cols=fk.to_cols,
                    on_delete=fk.on_delete,
                    inferred=fk.inferred,
                )
            )
        tspec.foreign_keys = norm_fks
        tspec.ddl = _build_clean_sqlite_ddl(tspec)

    # Materialize into in-memory SQLite
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF")

    for tspec in tables.values():
        try:
            conn.execute(tspec.ddl)
        except sqlite3.Error as exc:
            warnings.append(f"Could not create table '{tspec.name}' from dump: {exc}")

    for raw_tname, cols, rows in deferred_inserts:
        canon_t = lower_to_canon.get(raw_tname.lower())
        if not canon_t:
            warnings.append(f"Skipped INSERT/COPY into unknown table '{raw_tname}'")
            continue
        tspec = tables[canon_t]
        target_cols = cols if cols else tspec.column_names()
        col_sql = ", ".join(_sqlite_quote(c) for c in target_cols)
        placeholders = ", ".join("?" for _ in target_cols)
        insert_sql = f"INSERT INTO {_sqlite_quote(canon_t)} ({col_sql}) VALUES ({placeholders})"  # noqa: S608 - parameterized values
        for row_vals in rows:
            if len(row_vals) != len(target_cols):
                warnings.append(
                    f"Skipped row in '{canon_t}': expected {len(target_cols)} values, got {len(row_vals)}"
                )
                continue
            try:
                conn.execute(insert_sql, row_vals)
            except sqlite3.Error as exc:
                warnings.append(f"Skipped row in '{canon_t}': {exc}")

    for raw_tname, set_pairs, where_pairs in deferred_updates:
        canon_t = lower_to_canon.get(raw_tname.lower())
        if not canon_t:
            continue
        set_sql = ", ".join(f"{_sqlite_quote(k)} = ?" for k, _ in set_pairs)
        where_sql = " AND ".join(f"{_sqlite_quote(k)} = ?" for k, _ in where_pairs)
        params = [v for _, v in set_pairs] + [v for _, v in where_pairs]
        try:
            conn.execute(f"UPDATE {_sqlite_quote(canon_t)} SET {set_sql} WHERE {where_sql}", params)  # noqa: S608 - parameterized values
        except sqlite3.Error as exc:
            warnings.append(f"Skipped UPDATE on '{canon_t}': {exc}")

    conn.commit()

    for tspec in tables.values():
        try:
            cnt = conn.execute(f"SELECT COUNT(*) FROM {_sqlite_quote(tspec.name)}").fetchone()[0]  # noqa: S608 - quoted identifier
            tspec.row_count = int(cnt)
        except sqlite3.Error:
            tspec.row_count = 0

    schema = SchemaGraph(
        source=source_label,
        source_type="sql_dump",
        tables=tables,
        warnings=warnings,
    )
    return ParsedSqlDump(
        connection=conn,
        schema=schema,
        statements_parsed=len(statements),
        warnings=warnings,
    )
