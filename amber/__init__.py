"""Amber — The one-row database slicer with FK graph crawling and deterministic PII anonymization."""

from __future__ import annotations

from .anonymizer import anonymize_slice, classify_column
from .config import load_config, write_default_config
from .demo import build_demo_database, run_demo
from .exporter import (
    export_json,
    export_sql,
    export_sqlite,
    format_graph_mermaid,
    format_graph_text,
)
from .introspect import introspect_sqlite, open_database, topological_table_order
from .models import (
    AnonymizationReport,
    ColumnSpec,
    ForeignKeySpec,
    SchemaGraph,
    SliceConfig,
    SliceResult,
    TableSpec,
    TargetCondition,
    TargetSpec,
)
from .slicer import parse_target_expression, slice_connection, slice_database
from .sql_parser import ParsedSqlDump, load_sql_dump
from .integrity import VerificationReport, verify_slice

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "AnonymizationReport",
    "ColumnSpec",
    "ForeignKeySpec",
    "ParsedSqlDump",
    "SchemaGraph",
    "SliceConfig",
    "SliceResult",
    "TableSpec",
    "TargetCondition",
    "TargetSpec",
    "VerificationReport",
    "anonymize_slice",
    "build_demo_database",
    "classify_column",
    "export_json",
    "export_sql",
    "export_sqlite",
    "format_graph_mermaid",
    "format_graph_text",
    "introspect_sqlite",
    "load_config",
    "load_sql_dump",
    "open_database",
    "parse_target_expression",
    "run_demo",
    "slice_connection",
    "slice_database",
    "topological_table_order",
    "verify_slice",
    "write_default_config",
]
