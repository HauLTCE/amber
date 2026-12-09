"""Core data structures (Intermediate Representation) for Amber."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ColumnSpec:
    """Represents a single column in a database table."""

    name: str
    col_type: str = "TEXT"
    nullable: bool = True
    primary_key: bool = False
    pk_position: int = 0  # 1-based position in composite PK, 0 if not PK
    unique: bool = False
    default: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "type": self.col_type,
            "nullable": self.nullable,
            "primary_key": self.primary_key,
        }
        if self.pk_position:
            data["pk_position"] = self.pk_position
        if self.unique:
            data["unique"] = True
        if self.default is not None:
            data["default"] = self.default
        return data


@dataclass(frozen=True)
class ForeignKeySpec:
    """Represents a foreign key relationship from_table(from_cols) -> to_table(to_cols)."""

    from_table: str
    from_cols: tuple[str, ...]
    to_table: str
    to_cols: tuple[str, ...]
    on_delete: str = "NO ACTION"
    inferred: bool = False

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "from_table": self.from_table,
            "from_cols": list(self.from_cols),
            "to_table": self.to_table,
            "to_cols": list(self.to_cols),
        }
        if self.on_delete and self.on_delete != "NO ACTION":
            data["on_delete"] = self.on_delete
        if self.inferred:
            data["inferred"] = True
        return data


@dataclass
class TableSpec:
    """Represents a database table, its columns, primary key, and foreign keys."""

    name: str
    columns: list[ColumnSpec] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKeySpec] = field(default_factory=list)
    ddl: str = ""
    row_count: int = 0

    def column_map(self) -> dict[str, ColumnSpec]:
        return {c.name: c for c in self.columns}

    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]

    def find_column(self, name: str) -> ColumnSpec | None:
        low = name.lower()
        for col in self.columns:
            if col.name.lower() == low:
                return col
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "row_count": self.row_count,
            "primary_key": list(self.primary_key),
            "columns": [c.to_dict() for c in self.columns],
            "foreign_keys": [fk.to_dict() for fk in self.foreign_keys],
        }


@dataclass
class SchemaGraph:
    """Full database schema with outgoing (parent) and incoming (child) FK adjacency."""

    source: str
    source_type: str = "sqlite"  # sqlite, sql_dump
    tables: dict[str, TableSpec] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def find_table(self, name: str) -> TableSpec | None:
        if name in self.tables:
            return self.tables[name]
        low = name.lower()
        for tname, tspec in self.tables.items():
            if tname.lower() == low:
                return tspec
        return None

    def outgoing_fks(self, table_name: str) -> list[ForeignKeySpec]:
        tspec = self.tables.get(table_name)
        return list(tspec.foreign_keys) if tspec else []

    def incoming_fks(self, table_name: str) -> list[ForeignKeySpec]:
        result: list[ForeignKeySpec] = []
        for tspec in self.tables.values():
            for fk in tspec.foreign_keys:
                if fk.to_table == table_name:
                    result.append(fk)
        return result

    def all_fks(self) -> list[ForeignKeySpec]:
        fks: list[ForeignKeySpec] = []
        for tname in sorted(self.tables):
            fks.extend(self.tables[tname].foreign_keys)
        return fks

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "source_type": self.source_type,
            "table_count": len(self.tables),
            "foreign_key_count": len(self.all_fks()),
            "tables": {k: self.tables[k].to_dict() for k in sorted(self.tables)},
            "warnings": list(self.warnings),
        }


@dataclass
class TargetCondition:
    """Single column predicate inside a target expression (e.g. id = 88412)."""

    column: str
    operator: str  # "=" or "IN"
    values: list[Any]


@dataclass
class TargetSpec:
    """Parsed --target expression pointing to one or more seed rows in a table."""

    raw: str
    table: str
    conditions: list[TargetCondition] = field(default_factory=list)


@dataclass
class SliceConfig:
    """Configuration controlling how Amber slices, anonymizes, and exports rows."""

    depth: int = 2
    parents_only: bool = False
    expand_ancestors: bool = False
    max_children_per_table: int = 50
    max_total_rows: int = 5000
    infer_fks: bool = False
    include_tables: list[str] = field(default_factory=list)
    exclude_tables: list[str] = field(default_factory=list)
    anonymize: bool = False
    strict_anonymize: bool = False
    seed: int = 42
    salt: str = ""
    redact_columns: list[str] = field(default_factory=list)
    keep_columns: list[str] = field(default_factory=list)
    custom_fks: list[ForeignKeySpec] = field(default_factory=list)
    dialect: str = "sqlite"  # sqlite, postgres, mysql
    include_schema: bool = False


@dataclass
class AnonymizationReport:
    """Summary of PII columns and cell values anonymized in a slice."""

    enabled: bool = False
    strict: bool = False
    columns_anonymized: dict[str, str] = field(default_factory=dict)  # "table.col" -> category
    values_anonymized: int = 0
    skipped_key_columns: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "strict": self.strict,
            "columns_anonymized": dict(sorted(self.columns_anonymized.items())),
            "values_anonymized": self.values_anonymized,
            "skipped_key_columns": sorted(set(self.skipped_key_columns)),
        }


@dataclass
class SliceResult:
    """Complete result of slicing a database around one or more target rows."""

    schema: SchemaGraph
    targets: list[str]
    rows: dict[str, list[dict[str, Any]]]  # table_name -> list of row dicts
    table_order: list[str]
    deferred_updates: list[tuple[str, dict[str, Any], dict[str, Any]]] = field(default_factory=list)
    source_total_rows: int = 0
    anonymization: AnonymizationReport = field(default_factory=AnonymizationReport)
    truncated_tables: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def total_rows(self) -> int:
        return sum(len(r) for r in self.rows.values())

    @property
    def table_counts(self) -> dict[str, int]:
        return {t: len(self.rows[t]) for t in self.table_order if self.rows.get(t)}

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.schema.source,
            "source_type": self.schema.source_type,
            "targets": list(self.targets),
            "table_order": [t for t in self.table_order if self.rows.get(t)],
            "table_counts": self.table_counts,
            "total_rows": self.total_rows,
            "source_total_rows": self.source_total_rows,
            "deferred_update_count": len(self.deferred_updates),
            "anonymization": self.anonymization.to_dict(),
            "truncated_tables": dict(sorted(self.truncated_tables.items())),
            "warnings": list(self.warnings),
            "rows": {t: self.rows[t] for t in self.table_order if self.rows.get(t)},
        }
