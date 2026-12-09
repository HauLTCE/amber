"""Deterministic, FK-safe and UNIQUE-preserving PII anonymizer for Amber slices."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from typing import Any, Iterable

from .models import AnonymizationReport, SchemaGraph, SliceResult

_FIRST_NAMES = [
    "Linh", "Marcus", "Hannah", "Kenji", "Sofia", "David", "Priya", "Lucas",
    "Nadia", "Owen", "Mei", "Carlos", "Elena", "Samir", "Tessa", "Noah",
    "Aria", "Julian", "Klara", "Mateo", "Yuki", "Darius", "Sienna", "Victor",
]
_LAST_NAMES = [
    "Nguyen", "Patel", "Chen", "Silva", "Kowalski", "Okafor", "Rossi", "Kim",
    "Bennett", "Alvarez", "Sato", "Haddad", "Larsen", "Brooks", "Tran", "Vargas",
    "Novak", "Mercer", "Bauer", "Sorensen", "Reyes", "Kato", "Walsh", "Moreau",
]
_STREETS = [
    "Cedar", "Maple", "Harbor", "Oakridge", "Pine", "Riverview",
    "Willow", "Summit", "Meadow", "Cypress", "Birch", "Alder",
]
_STREET_SUFFIXES = ["St", "Ave", "Blvd", "Ln", "Rd", "Way"]

_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|\d+")
_EMAIL_VALUE_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SECRET_VALUE_RE = re.compile(
    r"^(?:sk_(?:live|test)_[A-Za-z0-9]{12,}|ghp_[A-Za-z0-9]{20,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|AKIA[0-9A-Z]{16})$"
)

# Column-token classification rules (ordered by specificity)
_CATEGORY_RULES: list[tuple[str, set[str], set[str]]] = [
    # (category, exact_names, token_matches)
    ("password", {"password", "passwd", "pwd", "password_hash", "passhash", "hashed_password"}, {"password", "passwd", "passhash"}),
    ("secret", {"api_key", "apikey", "secret", "secret_key", "access_token", "refresh_token", "auth_token", "private_key", "session_token", "token"}, {"secret", "apikey", "token"}),
    ("email", {"email", "email_address", "e_mail", "contact_email", "user_email"}, {"email"}),
    ("ssn", {"ssn", "social_security", "tax_id", "national_id", "passport_no", "passport_number"}, {"ssn", "passport"}),
    ("card", {"credit_card", "card_number", "cc_number", "iban", "bank_account", "account_number"}, {"iban"}),
    ("phone", {"phone", "phone_number", "mobile", "mobile_number", "telephone", "tel", "cell"}, {"phone", "mobile", "telephone"}),
    ("ip", {"ip", "ip_address", "client_ip", "remote_ip", "last_ip"}, set()),
    ("first_name", {"first_name", "firstname", "given_name"}, set()),
    ("last_name", {"last_name", "lastname", "surname", "family_name"}, set()),
    ("full_name", {"full_name", "fullname", "display_name", "contact_name", "customer_name", "recipient_name"}, set()),
    ("address", {"address", "street", "street_address", "address_line1", "address_line2", "billing_address", "shipping_address"}, {"street", "address"}),
    ("dob", {"dob", "date_of_birth", "birth_date", "birthdate"}, {"birthdate"}),
]


def _col_tokens(name: str) -> list[str]:
    tokens: list[str] = []
    for part in re.split(r"[_-]+", name):
        if not part:
            continue
        found = _CAMEL_SPLIT_RE.findall(part)
        if found:
            tokens.extend(t.lower() for t in found)
        else:
            tokens.append(part.lower())
    return tokens


def classify_column(
    table_name: str,
    col_name: str,
    sample_values: Iterable[Any] = (),
) -> str | None:
    """Classify a column into a PII category based on its name tokens or sample values."""
    low = col_name.lower()
    tokens = set(_col_tokens(col_name))

    # Avoid false positives on non-PII columns like 'product_name', 'company_name', 'ip_count'
    if low == "name" and table_name.lower() in {"users", "user", "customers", "customer", "employees", "employee", "people", "person", "contacts", "contact", "members", "member", "profiles", "profile"}:
        return "full_name"

    for category, exact_names, token_matches in _CATEGORY_RULES:
        if low in exact_names:
            return category
        if token_matches and (tokens & token_matches):
            return category

    if "card" in tokens and ("num" in tokens or "number" in tokens or "last4" in tokens):
        return "card"
    if "birth" in tokens and "date" in tokens:
        return "dob"

    # Value-based inspection for generic columns (e.g. 'contact', 'credential')
    for val in sample_values:
        if not isinstance(val, str) or len(val) < 5:
            continue
        s = val.strip()
        if _EMAIL_VALUE_RE.match(s):
            return "email"
        if _SECRET_VALUE_RE.match(s):
            return "secret"

    return None


def _key_columns_for_table(schema: SchemaGraph, table_name: str) -> set[str]:
    """Return all PK and FK columns (both outgoing and incoming) for a table."""
    tspec = schema.tables.get(table_name)
    if not tspec:
        return set()
    keys = {c.lower() for c in tspec.primary_key}
    for fk in tspec.foreign_keys:
        keys.update(c.lower() for c in fk.from_cols)
    for fk in schema.incoming_fks(table_name):
        keys.update(c.lower() for c in fk.to_cols)
    return keys


def _hmac_digest(key_bytes: bytes, namespace: str, value: Any) -> bytes:
    msg = f"{namespace}:{type(value).__name__}:{value}".encode("utf-8", errors="replace")
    return hmac.new(key_bytes, msg, hashlib.sha256).digest()


def _synthesize_replacement(
    category: str,
    original: Any,
    digest: bytes,
    *,
    strict: bool,
    is_unique: bool,
) -> Any:
    if original is None:
        return None

    hex8 = digest[:4].hex()
    n1 = int.from_bytes(digest[0:4], "big")
    n2 = int.from_bytes(digest[4:8], "big")
    n3 = int.from_bytes(digest[8:12], "big")

    if strict:
        if isinstance(original, (int, float)) and not isinstance(original, bool):
            return 100000 + (n1 % 899999)
        return f"[REDACTED_{category.upper()}_{hex8}]"

    if category == "email":
        fn = _FIRST_NAMES[n1 % len(_FIRST_NAMES)].lower()
        ln = _LAST_NAMES[n2 % len(_LAST_NAMES)].lower()
        return f"{fn}.{ln}.{hex8[:6]}@example.test"

    if category == "password":
        return f"$amber$redacted${digest[:12].hex()}"

    if category == "secret":
        return f"amber_redacted_{digest[:10].hex()}"

    if category == "phone":
        a = 200 + (n1 % 799)
        b = 1000 + (n2 % 8999)
        return f"+1-555-{a:03d}-{b:04d}"

    if category == "ssn":
        return f"900-{10 + (n1 % 89):02d}-{1000 + (n2 % 8999):04d}"

    if category == "card":
        return f"4111-1111-1111-{1000 + (n1 % 8999):04d}"

    if category == "ip":
        return f"198.51.100.{1 + (n1 % 253)}"

    if category == "first_name":
        base = _FIRST_NAMES[n1 % len(_FIRST_NAMES)]
        return f"{base}_{hex8[:4]}" if is_unique else base

    if category == "last_name":
        base = _LAST_NAMES[n1 % len(_LAST_NAMES)]
        return f"{base}_{hex8[:4]}" if is_unique else base

    if category == "full_name":
        base = f"{_FIRST_NAMES[n1 % len(_FIRST_NAMES)]} {_LAST_NAMES[n2 % len(_LAST_NAMES)]}"
        return f"{base} ({hex8[:4]})" if is_unique else base

    if category == "address":
        num = 100 + (n1 % 8899)
        st = _STREETS[n2 % len(_STREETS)]
        sfx = _STREET_SUFFIXES[n3 % len(_STREET_SUFFIXES)]
        return f"{num} {st} {sfx}"

    if category == "dob":
        year = 1965 + (n1 % 38)
        month = 1 + (n2 % 12)
        day = 1 + (n3 % 28)
        return f"{year:04d}-{month:02d}-{day:02d}"

    # Generic redacted column fallback
    if isinstance(original, (int, float)) and not isinstance(original, bool):
        return 100000 + (n1 % 899999)
    return f"redacted_{hex8}"


def _parse_col_selectors(items: Iterable[str]) -> set[tuple[str, str]]:
    """Parse 'table.col' or 'col' selectors into lowercase (table_or_star, col) pairs."""
    out: set[tuple[str, str]] = set()
    for item in items:
        s = item.strip().lower()
        if not s:
            continue
        if "." in s:
            t, c = s.split(".", 1)
            out.add((t.strip(), c.strip()))
        else:
            out.add(("*", s))
    return out


def anonymize_slice(
    result: SliceResult,
    *,
    seed: int = 42,
    salt: str = "",
    strict: bool = False,
    redact_columns: Iterable[str] = (),
    keep_columns: Iterable[str] = (),
) -> AnonymizationReport:
    """Anonymize PII columns in-place on a SliceResult deterministically while preserving FKs."""
    effective_salt = salt or os.environ.get("AMBER_ANON_SALT", "") or f"amber-seed-{seed}"
    key_bytes = effective_salt.encode("utf-8")

    explicit_redact = _parse_col_selectors(redact_columns)
    explicit_keep = _parse_col_selectors(keep_columns)

    report = AnonymizationReport(enabled=True, strict=strict)

    for tname, rows in result.rows.items():
        if not rows:
            continue
        tspec = result.schema.tables.get(tname)
        if not tspec:
            continue
        key_cols = _key_columns_for_table(result.schema, tname)
        t_low = tname.lower()

        for col in tspec.columns:
            c_low = col.name.lower()
            is_kept = (t_low, c_low) in explicit_keep or ("*", c_low) in explicit_keep
            if is_kept:
                continue

            is_forced = (t_low, c_low) in explicit_redact or ("*", c_low) in explicit_redact
            samples = [r.get(col.name) for r in rows[:10] if r.get(col.name) is not None]
            category = classify_column(tname, col.name, samples)
            if is_forced and category is None:
                category = "custom"
            if category is None:
                continue

            if c_low in key_cols and not is_forced:
                report.skipped_key_columns.append(f"{tname}.{col.name}")
                continue

            report.columns_anonymized[f"{tname}.{col.name}"] = category
            for row in rows:
                orig = row.get(col.name)
                if orig is None:
                    continue
                digest = _hmac_digest(key_bytes, f"{category}", orig)
                row[col.name] = _synthesize_replacement(
                    category,
                    orig,
                    digest,
                    strict=strict,
                    is_unique=col.unique,
                )
                report.values_anonymized += 1

    return report
