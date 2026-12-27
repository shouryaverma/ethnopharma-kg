"""
Strict Read-Only SQL Sandbox for LLM-generated Text-to-SQL queries.
Guarantees deterministic safety:
  - Only single SELECT or WITH ... SELECT statements allowed.
  - Blocks all DDL/DML/PRAGMA/ATTACH/LOAD_EXTENSION/stacked queries.
  - Allows SQLite's read-only string function REPLACE(str, a, b) while blocking REPLACE INTO.
  - Opens SQLite in OS-level read-only URI mode (?mode=ro).
  - Enforces an execution timeout via SQLite progress handler to prevent runaway queries.
"""

import re
import sqlite3
import time
from pathlib import Path

FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|EXEC|EXECUTE|LOAD_EXTENSION)\b"
    r"|\bREPLACE\s+INTO\b",
    re.IGNORECASE,
)


class UnsafeSQLError(ValueError):
    pass


def validate_readonly_sql(sql: str) -> str:
    cleaned = sql.strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()

    if not cleaned:
        raise UnsafeSQLError("Empty SQL query.")

    if ";" in cleaned or "--" in cleaned or "/*" in cleaned:
        raise UnsafeSQLError("Stacked statements and SQL comments are prohibited in sandboxed queries.")

    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        raise UnsafeSQLError("Only SELECT (or WITH ... SELECT) read-only queries are permitted.")

    if FORBIDDEN_KEYWORDS.search(cleaned):
        raise UnsafeSQLError("Query contains forbidden mutating or administrative SQL keywords.")

    return cleaned


def execute_sandboxed_sql(
    db_path: str | Path,
    sql: str,
    max_rows: int = 100,
    timeout_ms: int = 3000,
) -> list[dict]:
    safe_sql = validate_readonly_sql(sql)
    uri = f"file:{Path(db_path).resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row

    deadline = time.monotonic() + (timeout_ms / 1000.0)

    def _progress_check() -> int:
        return 1 if time.monotonic() > deadline else 0

    conn.set_progress_handler(_progress_check, 10000)
    try:
        cur = conn.execute(safe_sql)
        rows = cur.fetchmany(max_rows)
        return [dict(r) for r in rows]
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc).lower():
            raise UnsafeSQLError(f"SQL query exceeded {timeout_ms} ms execution limit.") from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
        conn.close()
