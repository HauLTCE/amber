"""Database schema introspection, implicit FK inference, and dependency graph analysis."""

from __future__ import annotations

import sqlite3
from collections import deque
from pathlib import Path
from typing import Iterable

from .models import ColumnSpec, ForeignKeySpec, SchemaGraph, TableSpec
from .sql_parser import load_sql_dump

SQL_DUMP_EXTENSIONS = {".sql", ".dump"}


def _sqlite_quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _plural_candidates(stem: str) -> list[str]:
    """Generate likely table name candidates for a foreign key column stem (e.g. 'company' -> 'companies')."""
    s = stem.lower()
    cands = [s, f"{s}s", f"{s}es"]
    if s.endswith("y") and len(s) > 1 and s[-2] not in "aeiou":
        cands.append(s[:-1] + "ies")
    if s.endswith("s"):
        cands.append(s[:-1])
    return cands


def introspect_sqlite(
    conn: sqlite3.Connection,
    source_label: str = ":memory:",
    *,
    infer_fks: bool = False,
    custom_fks: Iterable[ForeignKeySpec] = (),
) -> SchemaGraph:
    """Introspect a live SQLite connection into a SchemaGraph."""
    schema = SchemaGraph(source=source_label, source_type="sqlite")

    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()

    for row in rows:
        tname = str(row[0])
        ddl = str(row[1] or "")

        # Columns
        col_rows = conn.execute(f"PRAGMA table_info({_sqlite_quote(tname)})").fetchall()
        columns: list[ColumnSpec] = []
        pk_pairs: list[tuple[int, str]] = []
        for crow in col_rows:
            cname = str(crow[1])
            ctype = str(crow[2] or "TEXT")
            notnull = bool(crow[3])
            default = str(crow[4]) if crow[4] is not None else None
            pk_pos = int(crow[5])
            if pk_pos > 0:
                pk_pairs.append((pk_pos, cname))
            columns.append(
                ColumnSpec(
                    name=cname,
                    col_type=ctype,
                    nullable=not (notnull or pk_pos > 0),
                    primary_key=pk_pos > 0,
                    pk_position=pk_pos,
                    default=default,
                )
            )
        pk_pairs.sort(key=lambda pair: pair[0])
        primary_key = [name for _, name in pk_pairs]

        # Unique single-column indexes
        unique_cols: set[str] = set()
        try:
            idx_rows = conn.execute(f"PRAGMA index_list({_sqlite_quote(tname)})").fetchall()
            for idx_row in idx_rows:
                idx_name = str(idx_row[1])
                is_unique = bool(idx_row[2])
                if not is_unique:
                    continue
                idx_cols = conn.execute(f"PRAGMA index_info({_sqlite_quote(idx_name)})").fetchall()
                if len(idx_cols) == 1 and idx_cols[0][2] is not None:
                    unique_cols.add(str(idx_cols[0][2]).lower())
        except sqlite3.Error:
            pass

        for col in columns:
            if col.name.lower() in unique_cols:
                col.unique = True

        # Foreign keys (grouped by FK id to preserve composite FKs)
        fk_groups: dict[int, list[tuple[int, str, str, str, str]]] = {}
        fk_rows = conn.execute(f"PRAGMA foreign_key_list({_sqlite_quote(tname)})").fetchall()
        for frow in fk_rows:
            fk_id = int(frow[0])
            seq = int(frow[1])
            to_table = str(frow[2])
            from_col = str(frow[3])
            to_col = str(frow[4] or "")
            on_delete = str(frow[6] or "NO ACTION")
            fk_groups.setdefault(fk_id, []).append((seq, to_table, from_col, to_col, on_delete))

        fks: list[ForeignKeySpec] = []
        for fk_id in sorted(fk_groups):
            entries = sorted(fk_groups[fk_id], key=lambda item: item[0])
            to_table = entries[0][1]
            from_cols = tuple(e[2] for e in entries)
            to_cols = tuple(e[3] for e in entries)
            on_delete = entries[0][4]
            fks.append(
                ForeignKeySpec(
                    from_table=tname,
                    from_cols=from_cols,
                    to_table=to_table,
                    to_cols=to_cols,
                    on_delete=on_delete,
                )
            )

        # Row count
        try:
            row_count = int(conn.execute(f"SELECT COUNT(*) FROM {_sqlite_quote(tname)}").fetchone()[0])  # noqa: S608 - quoted identifier
        except sqlite3.Error:
            row_count = 0

        schema.tables[tname] = TableSpec(
            name=tname,
            columns=columns,
            primary_key=primary_key,
            foreign_keys=fks,
            ddl=ddl,
            row_count=row_count,
        )

    # Resolve blank to_cols (SQLite allows omitting referenced col when it matches target PK)
    for tspec in schema.tables.values():
        resolved_fks: list[ForeignKeySpec] = []
        for fk in tspec.foreign_keys:
            target = schema.find_table(fk.to_table)
            target_name = target.name if target else fk.to_table
            to_cols = fk.to_cols
            if target and any(not c for c in to_cols):
                if len(target.primary_key) == len(fk.from_cols):
                    to_cols = tuple(target.primary_key)
                else:
                    to_cols = tuple(c or "id" for c in to_cols)
            resolved_fks.append(
                ForeignKeySpec(
                    from_table=tspec.name,
                    from_cols=fk.from_cols,
                    to_table=target_name,
                    to_cols=to_cols,
                    on_delete=fk.on_delete,
                    inferred=fk.inferred,
                )
            )
        tspec.foreign_keys = resolved_fks

    apply_extra_fks(schema, infer_fks=infer_fks, custom_fks=custom_fks)
    return schema


def apply_extra_fks(
    schema: SchemaGraph,
    *,
    infer_fks: bool = False,
    custom_fks: Iterable[ForeignKeySpec] = (),
) -> None:
    """Attach user-defined custom_fks and optional naming-convention inferred FKs."""
    # 1. Custom FKs
    for cfk in custom_fks:
        src = schema.find_table(cfk.from_table)
        dst = schema.find_table(cfk.to_table)
        if not src or not dst:
            schema.warnings.append(
                f"Ignored custom FK {cfk.from_table}({','.join(cfk.from_cols)}) -> {cfk.to_table}: table not found"
            )
            continue
        norm = ForeignKeySpec(
            from_table=src.name,
            from_cols=cfk.from_cols,
            to_table=dst.name,
            to_cols=cfk.to_cols,
            inferred=True,
        )
        if norm not in src.foreign_keys:
            src.foreign_keys.append(norm)

    if not infer_fks:
        return

    # 2. Heuristic implicit FK inference (*_id -> target_table.id, parent_id -> self.id)
    lower_tables = {tname.lower(): tname for tname in schema.tables}
    for tname, tspec in schema.tables.items():
        existing_from = {fk.from_cols for fk in tspec.foreign_keys}
        for col in tspec.columns:
            if col.primary_key and len(tspec.primary_key) == 1:
                continue
            cname_low = col.name.lower()
            if not cname_low.endswith("_id") or cname_low == "_id":
                continue
            if (col.name,) in existing_from:
                continue

            stem = cname_low[:-3]
            target_table: str | None = None
            if stem in {"parent", "manager", "supervisor", "owner_parent"} and tspec.primary_key:
                # Self-referencing heuristic if stem is parent/manager and no 'parents'/'managers' table exists
                if not any(c in lower_tables for c in _plural_candidates(stem)):
                    target_table = tname
            if target_table is None:
                for cand in _plural_candidates(stem):
                    if cand in lower_tables:
                        target_table = lower_tables[cand]
                        break
            if target_table is None:
                continue
            target_spec = schema.tables[target_table]
            if len(target_spec.primary_key) == 1:
                to_col = target_spec.primary_key[0]
            elif target_spec.find_column("id"):
                to_col = target_spec.find_column("id").name  # type: ignore[union-attr]
            else:
                continue

            inferred = ForeignKeySpec(
                from_table=tname,
                from_cols=(col.name,),
                to_table=target_table,
                to_cols=(to_col,),
                inferred=True,
            )
            tspec.foreign_keys.append(inferred)
            existing_from.add((col.name,))


def open_database(
    db_path: str | Path,
    *,
    infer_fks: bool = False,
    custom_fks: Iterable[ForeignKeySpec] = (),
) -> tuple[sqlite3.Connection, SchemaGraph]:
    """Open either a SQLite database file or a .sql dump file and return (conn, SchemaGraph)."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    if path.suffix.lower() in SQL_DUMP_EXTENSIONS:
        sql_text = path.read_text(encoding="utf-8", errors="replace")
        parsed = load_sql_dump(sql_text, source_label=str(path))
        apply_extra_fks(parsed.schema, infer_fks=infer_fks, custom_fks=custom_fks)
        return parsed.connection, parsed.schema

    # Open SQLite in read-only URI mode so Amber never mutates the source DB
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    schema = introspect_sqlite(conn, source_label=str(path), infer_fks=infer_fks, custom_fks=custom_fks)
    return conn, schema


def topological_table_order(
    schema: SchemaGraph,
    tables_subset: Iterable[str] | None = None,
) -> tuple[list[str], list[ForeignKeySpec]]:
    """
    Compute topological insertion order (parents before children) using Kahn's algorithm.

    Returns (ordered_tables, cyclic_fks) where cyclic_fks are non-self foreign keys
    participating in a table-level cycle.
    """
    active = set(tables_subset) if tables_subset is not None else set(schema.tables.keys())
    in_degree: dict[str, int] = {t: 0 for t in active}
    children_map: dict[str, set[str]] = {t: set() for t in active}
    edge_fks: dict[tuple[str, str], list[ForeignKeySpec]] = {}

    for tname in sorted(active):
        for fk in schema.outgoing_fks(tname):
            parent = fk.to_table
            if parent not in active or parent == tname:
                continue
            if tname not in children_map[parent]:
                children_map[parent].add(tname)
                in_degree[tname] += 1
            edge_fks.setdefault((parent, tname), []).append(fk)

    queue: deque[str] = deque(sorted(t for t, deg in in_degree.items() if deg == 0))
    order: list[str] = []

    while queue:
        node = queue.popleft()
        order.append(node)
        for child in sorted(children_map[node]):
            in_degree[child] -= 1
            if in_degree[child] == 0:
                queue.append(child)

    remaining = sorted(t for t in active if t not in set(order))
    cyclic_fks: list[ForeignKeySpec] = []
    if remaining:
        rem_set = set(remaining)
        for (parent, child), fks in edge_fks.items():
            if parent in rem_set and child in rem_set:
                cyclic_fks.extend(fks)
        order.extend(remaining)

    return order, cyclic_fks
