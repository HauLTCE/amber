# Changelog

## 1.0.0 (2026-12-09)

- Initial release of `amber` (`amber-dev` on PyPI).
- Zero-dependency Python 3.11+ package with `pip` / `pipx` installation and `python -m amber` support.
- Schema introspector for live SQLite databases (read-only URI mode) and pure-Python SQL dump parser supporting SQLite, PostgreSQL (including `ALTER TABLE ... ADD FOREIGN KEY` and `COPY ... FROM stdin`), and MySQL dumps.
- Optional implicit foreign-key inference (`--infer-fks`) and custom FK definitions in `amber.json`.
- Bidirectional foreign-key graph slicer with mandatory parent crawling, bounded child crawling (`--depth`, `--max-children`, `--parents-only`, `--include-table`, `--exclude-table`), composite primary/foreign key support, and automatic cycle breaking via deferred `UPDATE` statements.
- Deterministic, HMAC-salted PII anonymizer (`--anonymize`, `--strict-anonymize`, `AMBER_ANON_SALT`) that protects primary/foreign keys and `UNIQUE` constraints.
- Multi-dialect SQL exporter (`sqlite`, `postgres`, `mysql`), standalone SQLite `.db` exporter, JSON exporter, and Mermaid/ASCII schema graph viewer.
- Isolated in-memory SQLite verifier (`amber verify`) with statement allow-listing and `PRAGMA foreign_key_check`.
- CLI commands: `pull`, `graph`, `verify`, `init`, `demo`, and `doctor`.
