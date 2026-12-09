# AGENTS.md — `amber` CLI Reference

The one-row database slicer: pull minimal, referentially valid, anonymized slices from SQLite databases or SQL dumps (SQLite, PostgreSQL, MySQL).

## Global Flags
- `--version` — Print `amber <version>`.
- `-h, --help` — Show help.
- Env var `AMBER_ANON_SALT` — Optional salt for deterministic HMAC-SHA256 PII anonymization.

## Commands & Flags

### `amber pull --db <PATH> --target <EXPR> [options]`
Slice one or more target rows and their interconnected foreign-key graph.
- `--db <PATH>` **(required)** — Path to source SQLite `.db` file or `.sql` dump.
- `--target <EXPR>` **(required, repeatable)** — Row selector such as `"orders.id = 88412"`, `"users.email = 'a@b.com'"`, `"orders.id IN (1, 2)"`, or `"order_items.order_id = 42 AND order_items.line_no = 1"`.
- `-o, --out <PATH>` — Output file path (prints to stdout if omitted; required for `--format sqlite`).
- `--format {sql,sqlite,json}` — Output format (default: `sql`).
- `--dialect {sqlite,postgres,mysql}` — SQL dialect when `--format sql` (default: `sqlite`).
- `--include-schema` — Prepend `CREATE TABLE` DDL before `INSERT` statements.
- `--depth <INT>` — Maximum forward child crawl depth (default: `2`).
- `--parents-only` — Only pull mandatory ancestor rows (skip child rows).
- `--expand-ancestors` — Also crawl children of pulled parent rows.
- `--max-children <INT>` — Max child rows fetched per parent per table (default: `50`).
- `--max-rows <INT>` — Global cap for optional child rows (default: `5000`).
- `--infer-fks` — Infer missing foreign keys from `*_id` column naming conventions.
- `--include-table <NAME>` — Restrict child crawling to specific table(s) (repeatable).
- `--exclude-table <NAME>` — Exclude specific table(s) from child crawling (repeatable).
- `--anonymize` — Deterministically anonymize detected PII columns while preserving FKs and `UNIQUE` constraints.
- `--strict-anonymize` — Replace PII with deterministic `[REDACTED_<CATEGORY>_<HEX>]` tags.
- `--seed <INT>` — Deterministic anonymization seed (default: `42`).
- `--redact-column <SPEC>` — Force anonymization on `table.col` or `col` (repeatable).
- `--keep-column <SPEC>` — Exempt `table.col` or `col` from anonymization (repeatable).
- `--config <PATH>` — Path to `amber.json` config file.
- `--json` — Emit machine-readable JSON output/summary.

### `amber graph --db <PATH> [options]`
Inspect table schema, row counts, topological insertion order, foreign keys, and cycles.
- `--db <PATH>` **(required)** — Path to source SQLite `.db` file or `.sql` dump.
- `--infer-fks` — Include inferred `*_id` foreign keys.
- `--format {text,mermaid,json}` — Output format (default: `text`).
- `--config <PATH>` — Path to `amber.json` config file.
- `--json` — Emit JSON graph output.

### `amber verify <slice_file> [options]`
Verify a generated `.sql` or `.db` slice in an isolated in-memory SQLite DB with `PRAGMA foreign_keys = ON`.
- `slice_file` **(required)** — Path to `.sql` or `.db` slice file.
- `--schema <PATH>` — Optional source `.db` or schema `.sql` when `slice_file` omits `CREATE TABLE` DDL.
- `--json` — Emit JSON verification report.

### `amber init [path] [--force]`
Create a starter `amber.json` configuration file (`--force` overwrites an existing file).

### `amber demo [-o PATH] [--json]`
Run a self-contained local demo (build realistic DB -> slice 1 order -> anonymize -> export -> verify).

### `amber doctor [--json]`
Check Python and SQLite runtime readiness.

## Exit Codes & Agent Rules
- Always pass `--json` when parsing command output programmatically.
- Run `amber graph --db <PATH> --json` first to inspect table names and FKs before calling `amber pull`.
- Run `amber verify <slice_file> --json` after generating a slice to confirm `ok: true` and `fk_violation_count: 0`.
- Exit codes: `0` = success (or verification passed), `1` = runtime/config/verification error, `2` = CLI argument error.
