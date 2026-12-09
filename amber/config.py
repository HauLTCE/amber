"""Configuration loading and initialization for amber.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import ForeignKeySpec, SliceConfig

DEFAULT_CONFIG_FILENAME = "amber.json"
VALID_DIALECTS = {"sqlite", "postgres", "mysql"}


def _as_int(
    raw: dict[str, Any],
    key: str,
    default: int,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    val = raw.get(key, default)
    if val is None or isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"Invalid config value for '{key}': expected an integer, got {val!r}")
    if min_val is not None and val < min_val:
        raise ValueError(f"Invalid config value for '{key}': must be >= {min_val}, got {val}")
    if max_val is not None and val > max_val:
        raise ValueError(f"Invalid config value for '{key}': must be <= {max_val}, got {val}")
    return val


def _as_bool(raw: dict[str, Any], key: str, default: bool) -> bool:
    val = raw.get(key, default)
    if not isinstance(val, bool):
        raise ValueError(f"Invalid config value for '{key}': expected a boolean, got {val!r}")
    return val


def _as_str(raw: dict[str, Any], key: str, default: str) -> str:
    val = raw.get(key, default)
    if not isinstance(val, str):
        raise ValueError(f"Invalid config value for '{key}': expected a string, got {val!r}")
    return val


def _as_str_list(raw: dict[str, Any], key: str) -> list[str]:
    val = raw.get(key, [])
    if val is None:
        return []
    if not isinstance(val, list) or any(not isinstance(item, str) for item in val):
        raise ValueError(f"Invalid config value for '{key}': expected a list of strings")
    return [item.strip() for item in val if item.strip()]


def load_config(project_dir: str | Path = ".", config_path: str | Path | None = None) -> SliceConfig:
    """Load amber.json if present; raise FileNotFoundError if explicit config_path is missing."""
    if config_path is not None:
        target = Path(config_path)
        if not target.is_file():
            raise FileNotFoundError(f"Config file not found: {target}")
    else:
        base = Path(project_dir)
        target = (base.parent if base.is_file() else base) / DEFAULT_CONFIG_FILENAME
        if not target.is_file():
            return SliceConfig()

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {target}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(f"Invalid amber config in {target}: expected a JSON object")

    dialect = _as_str(raw, "dialect", "sqlite").lower()
    if dialect not in VALID_DIALECTS:
        raise ValueError(
            f"Invalid config value for 'dialect': expected one of {sorted(VALID_DIALECTS)}, got {dialect!r}"
        )

    custom_fks: list[ForeignKeySpec] = []
    raw_fks = raw.get("custom_fks", [])
    if raw_fks is not None:
        if not isinstance(raw_fks, list):
            raise ValueError(f"Invalid config value for 'custom_fks' in {target}: expected a list")
        for idx, item in enumerate(raw_fks):
            if not isinstance(item, dict):
                raise ValueError(f"Invalid custom_fks[{idx}] in {target}: expected object")
            from_table = item.get("from_table")
            to_table = item.get("to_table")
            from_cols = item.get("from_cols")
            to_cols = item.get("to_cols")
            if isinstance(from_cols, str):
                from_cols = [from_cols]
            if isinstance(to_cols, str):
                to_cols = [to_cols]
            if (
                not isinstance(from_table, str)
                or not isinstance(to_table, str)
                or not isinstance(from_cols, list)
                or not isinstance(to_cols, list)
                or not from_cols
                or len(from_cols) != len(to_cols)
            ):
                raise ValueError(
                    f"Invalid custom_fks[{idx}] in {target}: requires from_table, to_table, and equal-length from_cols/to_cols"
                )
            custom_fks.append(
                ForeignKeySpec(
                    from_table=from_table,
                    from_cols=tuple(str(c) for c in from_cols),
                    to_table=to_table,
                    to_cols=tuple(str(c) for c in to_cols),
                    inferred=True,
                )
            )

    return SliceConfig(
        depth=_as_int(raw, "depth", 2, min_val=0, max_val=20),
        parents_only=_as_bool(raw, "parents_only", False),
        expand_ancestors=_as_bool(raw, "expand_ancestors", False),
        max_children_per_table=_as_int(raw, "max_children_per_table", 50, min_val=0, max_val=100_000),
        max_total_rows=_as_int(raw, "max_total_rows", 5000, min_val=1, max_val=1_000_000),
        infer_fks=_as_bool(raw, "infer_fks", False),
        include_tables=_as_str_list(raw, "include_tables"),
        exclude_tables=_as_str_list(raw, "exclude_tables"),
        anonymize=_as_bool(raw, "anonymize", False),
        strict_anonymize=_as_bool(raw, "strict_anonymize", False),
        seed=_as_int(raw, "seed", 42),
        salt=_as_str(raw, "salt", ""),
        redact_columns=_as_str_list(raw, "redact_columns"),
        keep_columns=_as_str_list(raw, "keep_columns"),
        custom_fks=custom_fks,
        dialect=dialect,
        include_schema=_as_bool(raw, "include_schema", False),
    )


def write_default_config(target_dir: str | Path, *, force: bool = False) -> Path:
    """Write a starter amber.json configuration file into target_dir."""
    base = Path(target_dir)
    if base.is_file():
        out_path = base
    else:
        base.mkdir(parents=True, exist_ok=True)
        out_path = base / DEFAULT_CONFIG_FILENAME

    if out_path.exists() and not force:
        raise FileExistsError(f"Config file already exists: {out_path} (use --force to overwrite)")

    starter = {
        "depth": 2,
        "parents_only": False,
        "max_children_per_table": 50,
        "max_total_rows": 5000,
        "infer_fks": False,
        "anonymize": True,
        "strict_anonymize": False,
        "seed": 42,
        "dialect": "sqlite",
        "include_schema": False,
        "exclude_tables": ["audit_logs", "sessions"],
        "redact_columns": ["users.email", "users.password_hash"],
        "keep_columns": [],
        "custom_fks": [],
    }
    out_path.write_text(json.dumps(starter, indent=2) + "\n", encoding="utf-8")
    return out_path
