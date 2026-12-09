"""Bidirectional foreign-key database slicer with cycle and composite-key support."""

from __future__ import annotations

import copy
import re
import sqlite3
from collections import deque
from typing import Any, Sequence

from .anonymizer import anonymize_slice
from .introspect import open_database, topological_table_order
from .models import (
    ForeignKeySpec,
    SchemaGraph,
    SliceConfig,
    SliceResult,
    TableSpec,
    TargetCondition,
    TargetSpec,
)


def _sqlite_quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _parse_scalar_value(raw: str) -> Any:
    s = raw.strip()
    if not s:
        raise ValueError("Empty target value")
    if len(s) >= 2 and ((s[0] == "'" and s[-1] == "'") or (s[0] == '"' and s[-1] == '"')):
        inner = s[1:-1]
        if s[0] == "'":
            return inner.replace("''", "'")
        return inner.replace('""', '"')
    low = s.lower()
    if low == "true":
        return 1
    if low == "false":
        return 0
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        if any(ch in s for ch in (";", " ", "\t", "\n", "\r")):
            raise ValueError(
                f"Unquoted target value {s!r} contains whitespace or ';'. Wrap string values in single quotes."
            )
        return s


_COND_IN_RE = re.compile(
    r"^(?:([A-Za-z_][A-Za-z0-9_]*)\.)?([A-Za-z_][A-Za-z0-9_]*)\s+IN\s*\((.+)\)$",
    re.IGNORECASE,
)
_COND_EQ_RE = re.compile(
    r"^(?:([A-Za-z_][A-Za-z0-9_]*)\.)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$",
    re.IGNORECASE,
)


def parse_target_expression(raw: str, schema: SchemaGraph) -> TargetSpec:
    """
    Parse a safe target selector like:
      - "orders.id = 88412"
      - "users.email = 'alice@example.com'"
      - "orders.id IN (10, 11, 12)"
      - "order_items.order_id = 42 AND order_items.line_no = 1"
    """
    text = raw.strip()
    if not text:
        raise ValueError("Target expression cannot be empty")

    # Split on top-level AND (outside quotes)
    parts = re.split(r"\s+AND\s+(?=(?:[^'\"]*'[^'\"]*'|[^'\"]*\"[^'\"]*\")*[^'\"]*$)", text, flags=re.IGNORECASE)
    table_name: str | None = None
    conditions: list[TargetCondition] = []

    for part in parts:
        clause = part.strip()
        m_in = _COND_IN_RE.match(clause)
        if m_in:
            tbl, col, val_list = m_in.group(1), m_in.group(2), m_in.group(3)
            if tbl:
                if table_name is None:
                    table_name = tbl
                elif table_name.lower() != tbl.lower():
                    raise ValueError(f"Target expression mixes multiple tables: '{table_name}' and '{tbl}'")
            raw_items = [v.strip() for v in re.split(r",(?=(?:[^'\"]*'[^'\"]*'|[^'\"]*\"[^'\"]*\")*[^'\"]*$)", val_list)]
            values = [_parse_scalar_value(v) for v in raw_items if v]
            if not values:
                raise ValueError(f"Empty IN (...) list in target: {raw!r}")
            conditions.append(TargetCondition(column=col, operator="IN", values=values))
            continue

        m_eq = _COND_EQ_RE.match(clause)
        if m_eq:
            tbl, col, raw_val = m_eq.group(1), m_eq.group(2), m_eq.group(3)
            if tbl:
                if table_name is None:
                    table_name = tbl
                elif table_name.lower() != tbl.lower():
                    raise ValueError(f"Target expression mixes multiple tables: '{table_name}' and '{tbl}'")
            val = _parse_scalar_value(raw_val)
            conditions.append(TargetCondition(column=col, operator="=", values=[val]))
            continue

        raise ValueError(
            f"Invalid target expression {raw!r}. Expected format like \"orders.id = 88412\" or \"users.email = 'a@b.com'\"."
        )

    if not table_name:
        raise ValueError(f"Target expression must qualify the table name (e.g. 'orders.id = 1'): {raw!r}")

    tspec = schema.find_table(table_name)
    if tspec is None:
        available = ", ".join(sorted(schema.tables)) or "(none)"
        raise ValueError(f"Table '{table_name}' not found in database. Available tables: {available}")

    resolved_conditions: list[TargetCondition] = []
    for cond in conditions:
        cspec = tspec.find_column(cond.column)
        if cspec is None:
            avail_cols = ", ".join(tspec.column_names())
            raise ValueError(f"Column '{cond.column}' not found in table '{tspec.name}'. Available: {avail_cols}")
        resolved_conditions.append(
            TargetCondition(column=cspec.name, operator=cond.operator, values=cond.values)
        )

    return TargetSpec(raw=raw, table=tspec.name, conditions=resolved_conditions)


def _row_identity(tspec: TableSpec, row: dict[str, Any], rowid: Any | None = None) -> tuple[Any, ...]:
    if tspec.primary_key:
        return tuple(row.get(col) for col in tspec.primary_key)
    if rowid is not None:
        return ("__rowid__", rowid)
    return tuple(row.get(c.name) for c in tspec.columns)


def _select_rows(
    conn: sqlite3.Connection,
    tspec: TableSpec,
    where_sql: str,
    params: Sequence[Any],
    *,
    limit: int | None = None,
) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
    col_names = tspec.column_names()
    col_sql = ", ".join(_sqlite_quote(c) for c in col_names)
    use_rowid = not bool(tspec.primary_key)
    select_prefix = f"rowid AS __amber_rowid__, {col_sql}" if use_rowid else col_sql
    sql = f"SELECT {select_prefix} FROM {_sqlite_quote(tspec.name)} WHERE {where_sql}"  # noqa: S608 - parameterized values
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    try:
        cur = conn.execute(sql, list(params))
    except sqlite3.OperationalError:
        # WITHOUT ROWID table fallback
        use_rowid = False
        sql = f"SELECT {col_sql} FROM {_sqlite_quote(tspec.name)} WHERE {where_sql}"  # noqa: S608 - parameterized values
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        cur = conn.execute(sql, list(params))

    out: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for r in cur.fetchall():
        rowid = r[0] if use_rowid else None
        offset = 1 if use_rowid else 0
        row_dict = {col_names[i]: r[i + offset] for i in range(len(col_names))}
        ident = _row_identity(tspec, row_dict, rowid)
        out.append((ident, row_dict))
    return out


def _order_rows_and_break_cycles(
    schema: SchemaGraph,
    selected: dict[str, dict[tuple[Any, ...], dict[str, Any]]],
    table_order: list[str],
    cyclic_fks: list[ForeignKeySpec],
) -> tuple[dict[str, list[dict[str, Any]]], list[tuple[str, dict[str, Any], dict[str, Any]]], list[str]]:
    """
    Order rows within each table (handling self-FK hierarchies) and break both
    self-FK cycles and cross-table FK cycles using nullable deferred UPDATEs.
    """
    warnings: list[str] = []
    deferred_updates: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    # Work on deep copies so we can safely null cyclic FK columns for initial INSERT
    working: dict[str, list[tuple[tuple[Any, ...], dict[str, Any]]]] = {
        t: [(ident, copy.deepcopy(row)) for ident, row in sorted(rows_map.items(), key=lambda x: str(x[0]))]
        for t, rows_map in selected.items()
        if rows_map
    }

    # 1. Break cross-table cycles where a child table appears BEFORE its parent in table_order
    pos = {t: idx for idx, t in enumerate(table_order)}
    for fk in cyclic_fks:
        if fk.from_table not in working or fk.to_table not in working:
            continue
        if pos.get(fk.from_table, 0) < pos.get(fk.to_table, 0):
            tspec = schema.tables[fk.from_table]
            if not tspec.primary_key:
                warnings.append(
                    f"Cyclic FK {fk.from_table}({','.join(fk.from_cols)}) -> {fk.to_table} cannot be deferred without a primary key."
                )
                continue
            all_nullable = all(
                (tspec.find_column(c) is not None and tspec.find_column(c).nullable)  # type: ignore[union-attr]
                for c in fk.from_cols
            )
            if not all_nullable:
                warnings.append(
                    f"Cyclic FK {fk.from_table}({','.join(fk.from_cols)}) -> {fk.to_table} has NOT NULL column(s); deferred FK checks may be required."
                )
                continue
            for _, row in working[fk.from_table]:
                if any(row.get(c) is not None for c in fk.from_cols):
                    pk_dict = {pk: row[pk] for pk in tspec.primary_key}
                    upd_dict = {c: row[c] for c in fk.from_cols}
                    for c in fk.from_cols:
                        row[c] = None
                    deferred_updates.append((fk.from_table, pk_dict, upd_dict))

    # 2. Order rows within tables that have self-referencing FKs (parents before children)
    ordered_rows: dict[str, list[dict[str, Any]]] = {}
    for tname in table_order:
        items = working.get(tname)
        if not items:
            continue
        tspec = schema.tables[tname]
        self_fks = [fk for fk in tspec.foreign_keys if fk.to_table == tname]
        if not self_fks:
            ordered_rows[tname] = [row for _, row in items]
            continue

        # Build intra-table dependency map
        id_to_row = {ident: row for ident, row in items}
        # Map referenced to_cols tuple -> ident
        col_lookup: dict[tuple[str, ...], dict[tuple[Any, ...], tuple[Any, ...]]] = {}
        for fk in self_fks:
            if fk.to_cols not in col_lookup:
                col_lookup[fk.to_cols] = {
                    tuple(row.get(c) for c in fk.to_cols): ident for ident, row in items
                }

        deps: dict[tuple[Any, ...], set[tuple[Any, ...]]] = {ident: set() for ident, _ in items}
        dependents: dict[tuple[Any, ...], set[tuple[Any, ...]]] = {ident: set() for ident, _ in items}
        self_loop_rows: list[tuple[tuple[Any, ...], ForeignKeySpec]] = []

        for ident, row in items:
            for fk in self_fks:
                ref_vals = tuple(row.get(c) for c in fk.from_cols)
                if any(v is None for v in ref_vals):
                    continue
                parent_ident = col_lookup[fk.to_cols].get(ref_vals)
                if parent_ident is None:
                    continue
                if parent_ident == ident:
                    self_loop_rows.append((ident, fk))
                    continue
                deps[ident].add(parent_ident)
                dependents[parent_ident].add(ident)

        # Defer direct self-loops (row pointing to itself)
        for ident, fk in self_loop_rows:
            row = id_to_row[ident]
            if tspec.primary_key and all(
                tspec.find_column(c) is not None and tspec.find_column(c).nullable  # type: ignore[union-attr]
                for c in fk.from_cols
            ):
                pk_dict = {pk: row[pk] for pk in tspec.primary_key}
                upd_dict = {c: row[c] for c in fk.from_cols}
                for c in fk.from_cols:
                    row[c] = None
                deferred_updates.append((tname, pk_dict, upd_dict))

        # Kahn's topological sort on rows
        ready = deque(sorted((ident for ident, d in deps.items() if not d), key=str))
        row_order: list[tuple[Any, ...]] = []
        while ready:
            cur = ready.popleft()
            row_order.append(cur)
            for child in sorted(dependents[cur], key=str):
                deps[child].discard(cur)
                if not deps[child]:
                    ready.append(child)

        # Break any remaining intra-table cycle (e.g. A -> B -> A)
        remaining = [ident for ident, _ in items if ident not in set(row_order)]
        if remaining:
            for ident in remaining:
                row = id_to_row[ident]
                for fk in self_fks:
                    if tspec.primary_key and any(row.get(c) is not None for c in fk.from_cols):
                        if all(
                            tspec.find_column(c) is not None and tspec.find_column(c).nullable  # type: ignore[union-attr]
                            for c in fk.from_cols
                        ):
                            pk_dict = {pk: row[pk] for pk in tspec.primary_key}
                            upd_dict = {c: row[c] for c in fk.from_cols}
                            for c in fk.from_cols:
                                row[c] = None
                            deferred_updates.append((tname, pk_dict, upd_dict))
                row_order.append(ident)

        ordered_rows[tname] = [id_to_row[ident] for ident in row_order]

    return ordered_rows, deferred_updates, warnings


def slice_connection(
    conn: sqlite3.Connection,
    schema: SchemaGraph,
    targets: Sequence[str],
    config: SliceConfig | None = None,
) -> SliceResult:
    """Slice a live SQLite connection using an already-introspected SchemaGraph."""
    cfg = config or SliceConfig()
    if not targets:
        raise ValueError("At least one --target expression is required")

    parsed_targets = [parse_target_expression(t, schema) for t in targets]
    include_set = {t.lower() for t in cfg.include_tables}
    exclude_set = {t.lower() for t in cfg.exclude_tables}

    selected: dict[str, dict[tuple[Any, ...], dict[str, Any]]] = {}
    # Track which rows have already been expanded upward (parents) and downward (children)
    parents_done: set[tuple[str, tuple[Any, ...]]] = set()
    children_done: set[tuple[str, tuple[Any, ...]]] = set()

    # Queue items: (table_name, row_ident, row_dict, can_crawl_children, child_depth)
    queue: deque[tuple[str, tuple[Any, ...], dict[str, Any], bool, int]] = deque()
    truncated_tables: dict[str, int] = {}
    warnings: list[str] = list(schema.warnings)
    total_selected = 0

    def _add_row(
        tname: str,
        ident: tuple[Any, ...],
        row: dict[str, Any],
        can_crawl_children: bool,
        child_depth: int,
        *,
        is_mandatory: bool = False,
    ) -> bool:
        nonlocal total_selected
        bucket = selected.setdefault(tname, {})
        is_new = ident not in bucket
        if is_new:
            if not is_mandatory and total_selected >= cfg.max_total_rows:
                truncated_tables[tname] = truncated_tables.get(tname, 0) + 1
                return False
            bucket[ident] = row
            total_selected += 1
        key = (tname, ident)
        if key not in parents_done or (can_crawl_children and key not in children_done):
            queue.append((tname, ident, bucket[ident], can_crawl_children, child_depth))
        return is_new

    # 1. Seed initial target rows
    for tspec_target in parsed_targets:
        tspec = schema.tables[tspec_target.table]
        clauses: list[str] = []
        params: list[Any] = []
        for cond in tspec_target.conditions:
            qcol = _sqlite_quote(cond.column)
            if cond.operator == "=":
                clauses.append(f"{qcol} = ?")
                params.append(cond.values[0])
            else:
                ph = ", ".join("?" for _ in cond.values)
                clauses.append(f"{qcol} IN ({ph})")
                params.extend(cond.values)
        where_sql = " AND ".join(clauses)
        matched = _select_rows(conn, tspec, where_sql, params)
        if not matched:
            warnings.append(f"Target matched 0 rows: {tspec_target.raw}")
        for ident, row in matched:
            _add_row(tspec.name, ident, row, can_crawl_children=not cfg.parents_only, child_depth=0, is_mandatory=True)

    # 2. Bidirectional BFS crawl
    while queue:
        tname, ident, row, can_crawl_children, child_depth = queue.popleft()
        key = (tname, ident)

        # 2a. Backward crawl (Parents — ALWAYS mandatory for referential integrity)
        if key not in parents_done:
            parents_done.add(key)
            for fk in schema.outgoing_fks(tname):
                parent_tspec = schema.tables.get(fk.to_table)
                if parent_tspec is None:
                    continue
                fk_vals = [row.get(c) for c in fk.from_cols]
                if any(v is None for v in fk_vals):
                    continue
                where_sql = " AND ".join(f"{_sqlite_quote(c)} = ?" for c in fk.to_cols)
                parent_rows = _select_rows(conn, parent_tspec, where_sql, fk_vals)
                for p_ident, p_row in parent_rows:
                    _add_row(
                        parent_tspec.name,
                        p_ident,
                        p_row,
                        can_crawl_children=cfg.expand_ancestors and not cfg.parents_only,
                        child_depth=child_depth + 1,
                        is_mandatory=True,
                    )

        # 2b. Forward crawl (Children — configurable depth, cap, and table filters)
        if (
            can_crawl_children
            and not cfg.parents_only
            and child_depth < cfg.depth
            and key not in children_done
        ):
            children_done.add(key)
            for fk in schema.incoming_fks(tname):
                child_tname = fk.from_table
                child_low = child_tname.lower()
                if child_low in exclude_set:
                    continue
                if include_set and child_low not in include_set:
                    continue
                child_tspec = schema.tables.get(child_tname)
                if child_tspec is None:
                    continue
                ref_vals = [row.get(c) for c in fk.to_cols]
                if any(v is None for v in ref_vals):
                    continue
                where_sql = " AND ".join(f"{_sqlite_quote(c)} = ?" for c in fk.from_cols)
                cap = cfg.max_children_per_table
                if cap <= 0:
                    continue
                # Fetch cap + 1 to detect truncation accurately
                child_rows = _select_rows(conn, child_tspec, where_sql, ref_vals, limit=cap + 1)
                if len(child_rows) > cap:
                    truncated_tables[child_tname] = truncated_tables.get(child_tname, 0) + (len(child_rows) - cap)
                    child_rows = child_rows[:cap]
                for c_ident, c_row in child_rows:
                    _add_row(
                        child_tname,
                        c_ident,
                        c_row,
                        can_crawl_children=True,
                        child_depth=child_depth + 1,
                        is_mandatory=False,
                    )

    # 3. Topological sort & cycle breaking
    active_tables = [t for t, rmap in selected.items() if rmap]
    table_order, cyclic_fks = topological_table_order(schema, active_tables)
    ordered_rows, deferred_updates, cycle_warnings = _order_rows_and_break_cycles(
        schema, selected, table_order, cyclic_fks
    )
    warnings.extend(cycle_warnings)

    source_total_rows = sum(tspec.row_count for tspec in schema.tables.values())
    result = SliceResult(
        schema=schema,
        targets=list(targets),
        rows=ordered_rows,
        table_order=table_order,
        deferred_updates=deferred_updates,
        source_total_rows=source_total_rows,
        truncated_tables=truncated_tables,
        warnings=warnings,
    )

    # 4. Optional deterministic PII anonymization
    if cfg.anonymize:
        result.anonymization = anonymize_slice(
            result,
            seed=cfg.seed,
            salt=cfg.salt,
            strict=cfg.strict_anonymize,
            redact_columns=cfg.redact_columns,
            keep_columns=cfg.keep_columns,
        )

    return result


def slice_database(
    db_path: str,
    targets: Sequence[str],
    config: SliceConfig | None = None,
) -> SliceResult:
    """Open a SQLite DB or SQL dump, slice around target row(s), and return SliceResult."""
    cfg = config or SliceConfig()
    conn, schema = open_database(
        db_path,
        infer_fks=cfg.infer_fks,
        custom_fks=cfg.custom_fks,
    )
    try:
        return slice_connection(conn, schema, targets, config=cfg)
    finally:
        conn.close()
