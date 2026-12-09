# amber

[![PyPI](https://img.shields.io/pypi/v/amber-dev)](https://pypi.org/project/amber-dev/)
[![Python](https://img.shields.io/pypi/pyversions/amber-dev)](https://pypi.org/project/amber-dev/)
[![License: MIT](https://img.shields.io/github/license/HauLTCE/amber)](LICENSE)

Sometimes a bug only reproduces on one specific user or order in a massive staging database. You cannot pull a 100GB dump onto your laptop just to debug one record, and copying a single row from `orders` fails immediately because it needs its `user`, which needs its `company`, which needs its `subscription`, plus its `order_items`, `products`, and `payments`.

`amber` takes a single database row selector, crawls the foreign-key graph backwards and forwards, plucks out only the exact minimal chain of interconnected rows needed for that record to exist legally, optionally anonymizes PII deterministically, and writes a tiny, referentially valid SQL seed file (or standalone SQLite `.db` / JSON bundle) you can load locally in seconds.

- **Zero runtime dependencies.** Pure Python 3.11+ standard library.
- **SQLite and SQL dumps.** Reads live SQLite databases in read-only mode, or parses SQLite, PostgreSQL (`INSERT` and `COPY ... FROM stdin`), and MySQL `.sql` dumps directly without needing a database server running.
- **Cycle-aware and FK-safe.** Handles composite keys, self-referencing hierarchies, and multi-table foreign-key cycles automatically via topological sorting and deferred `UPDATE` statements.
- **Deterministic PII anonymization.** Replaces emails, passwords, phones, cards, SSNs, addresses, and tokens using keyed HMAC hashing while keeping primary keys, foreign keys, and `UNIQUE` constraints intact.

## Get started

`amber` requires Python 3.11 or newer and uses only the Python standard library at runtime.

Install globally with `pipx` (recommended for CLI use):

```bash
pipx install amber-dev
```

Or install into a virtual environment with `pip`:

```bash
pip install amber-dev
```

Verify the installation and run the built-in end-to-end demo:

```bash
amber doctor
amber demo --out local_seed.sql
```

You can also run it directly from a checkout without installing:

```bash
git clone https://github.com/HauLTCE/amber.git
cd amber
python -m pip install -e .
python -m amber doctor
```

## What's new

- **Multi-dialect SQL dump parser:** Slice directly from PostgreSQL (`CREATE TABLE`, `ALTER TABLE ... ADD FOREIGN KEY`, `INSERT`, and `COPY ... FROM stdin`), MySQL, or SQLite `.sql` dumps with zero external drivers.
- **Smart bidirectional graph crawling:** Pulls mandatory parent chains to full depth without fanning back down into unrelated sibling rows, while bounding child crawling with `--depth`, `--max-children`, `--parents-only`, and table filters.
- **Cycle & self-FK breaking:** Topologically orders tables and intra-table hierarchies, automatically emitting deferred `UPDATE` statements for self-loops and cyclic foreign keys.
- **Deterministic anonymizer & verifier:** Keyed HMAC-SHA256 PII scrubbing (`AMBER_ANON_SALT`) plus `amber verify` to confirm zero foreign-key violations in an isolated in-memory SQLite database.

## Example

Pull one failing order plus its required parent chain and child line items, anonymize PII, emit a portable SQL seed file with schema DDL, and verify referential integrity:

```bash
# Inspect the foreign-key graph first
amber graph --db staging.db

# Slice a single order and its exact connected rows
amber pull --db staging.db --target "orders.id = 42" --anonymize --include-schema --out local_seed.sql

# Verify 0 foreign-key violations in an isolated database
amber verify local_seed.sql
```

```text
Sliced 11 rows (from 408) across 8 tables (4.1 KB) -> local_seed.sql
  plans                    1 row
  products                 2 rows
  subscriptions            1 row
  companies                1 row
  users                    2 rows
  orders                   1 row
  order_items              2 rows
  payments                 1 row
Anonymized 11 values across 7 columns
```

Export for PostgreSQL or MySQL, or materialize a ready-to-open SQLite `.db` slice:

```bash
amber pull --db pg_dump.sql --target "orders.id = 88412" --anonymize --dialect postgres --out seed_pg.sql
amber pull --db staging.db --target "orders.id = 42" --anonymize --format sqlite --out local_repro.db
```

## Compatibility and advanced use

### CLI reference

Global options `-h` / `--help` print usage and `--version` prints the version. `python -m amber` works as an alternative to `amber`.

| Command | What it does |
| --- | --- |
| `amber pull` | Slice target row(s) and their connected FK graph into `.sql`, `.db`, or `.json`. |
| `amber graph` | Inspect table schema, row counts, insertion order, FKs, and cycles (`text`, `mermaid`, `json`). |
| `amber verify <slice>` | Load a `.sql` or `.db` slice into an isolated SQLite DB and run `PRAGMA foreign_key_check`. |
| `amber init [path]` | Create a starter `amber.json` configuration file. |
| `amber demo` | Run a self-contained end-to-end demo (build DB, slice, anonymize, verify). |
| `amber doctor` | Check Python and SQLite runtime readiness. |

#### `amber pull`

| Flag | Default | Description |
| --- | --- | --- |
| `--db DB` | *(required)* | Path to source SQLite `.db` file or `.sql` dump. |
| `--target EXPR` | *(required)* | Row selector (e.g. `"orders.id = 42"`, `"users.email = 'a@b.com'"`, `"orders.id IN (1, 2)"`). Repeatable. |
| `-o, --out OUT` | stdout | Output file path (required for `--format sqlite`). |
| `--format {sql,sqlite,json}` | `sql` | Output format. |
| `--dialect {sqlite,postgres,mysql}` | `sqlite` | Target SQL dialect for `--format sql`. |
| `--include-schema` | off | Include `CREATE TABLE` DDL before `INSERT` statements. |
| `--depth DEPTH` | `2` | Maximum forward child crawl depth from target rows. |
| `--parents-only` | off | Only pull mandatory parent rows; skip child rows. |
| `--expand-ancestors` | off | Also crawl children of pulled ancestor rows. |
| `--max-children N` | `50` | Maximum child rows fetched per parent per table. |
| `--max-rows N` | `5000` | Global cap for optional child rows. |
| `--infer-fks` | off | Infer missing foreign keys from `*_id` column naming conventions. |
| `--include-table NAME` | all | Restrict child crawling to these table(s). Repeatable. |
| `--exclude-table NAME` | none | Skip these table(s) during child crawling. Repeatable. |
| `--anonymize` | off | Deterministically anonymize detected PII columns. |
| `--strict-anonymize` | off | Replace PII with deterministic `[REDACTED_<CATEGORY>_<HEX>]` tags. |
| `--seed SEED` | `42` | Seed for deterministic anonymization (or set `AMBER_ANON_SALT`). |
| `--redact-column COL` | none | Force anonymization on `table.col` or `col`. Repeatable. |
| `--keep-column COL` | none | Exempt `table.col` or `col` from anonymization. Repeatable. |
| `--config PATH` | auto | Path to `amber.json` config file. |
| `--json` | off | Emit machine-readable JSON output/summary. |

### Configuration (`amber.json`)

Run `amber init` to generate a starter `amber.json` for default crawl limits, excluded log tables, custom PII column rules, and custom foreign keys for databases that omit explicit FK constraints:

```json
{
  "depth": 2,
  "max_children_per_table": 50,
  "infer_fks": false,
  "anonymize": true,
  "dialect": "sqlite",
  "exclude_tables": ["audit_logs", "sessions"],
  "redact_columns": ["users.email", "users.password_hash"],
  "custom_fks": [
    {
      "from_table": "orders",
      "from_cols": ["user_id"],
      "to_table": "users",
      "to_cols": ["id"]
    }
  ]
}
```

### Python API

```python
from amber import SliceConfig, export_sql, slice_database, verify_slice

cfg = SliceConfig(depth=2, anonymize=True, dialect="postgres", include_schema=True)
result = slice_database("staging.db", ["orders.id = 42"], config=cfg)

sql = export_sql(result, dialect="postgres", include_schema=True, out_path="local_seed.sql")
print(result.table_counts)
```

### Running tests

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

## Keep the next update rolling

If `amber` saves you from downloading another 100GB staging dump just to reproduce one bug, you can support ongoing maintenance at [https://paypal.me/HauLTCE](https://paypal.me/HauLTCE).

## License

Released under [MIT](LICENSE).
