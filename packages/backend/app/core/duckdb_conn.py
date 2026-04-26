"""
DuckDB embedded connection — shared in-memory instance for the process.

Rules:
- One connection per process, protected by a threading.Lock.
- Views are registered at startup via register_parquet_view().
- execute_query() is the only function the rest of the app calls.
- Never import user-supplied SQL into this module; callers are responsible
  for building safe query strings.
"""
import logging
import threading
from pathlib import Path

import duckdb

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_conn: duckdb.DuckDBPyConnection | None = None


def get_duckdb() -> duckdb.DuckDBPyConnection:
    """Return the shared DuckDB connection, creating it lazily."""
    global _conn
    with _lock:
        if _conn is None:
            _conn = duckdb.connect(":memory:")
            logger.info("DuckDB in-memory connection created")
    return _conn


def register_parquet_view(table_name: str, path: Path) -> None:
    """Register a Parquet file as a named DuckDB view.

    Called once at startup per dataset.  Safe to call again — uses
    CREATE OR REPLACE VIEW so repeated startup calls are idempotent.
    """
    # path comes from hardcoded config, not user input — f-string is safe
    path_str = str(path.resolve()).replace("'", "''")
    sql = (
        f"CREATE OR REPLACE VIEW {table_name} AS "
        f"SELECT * FROM read_parquet('{path_str}')"
    )
    conn = get_duckdb()
    with _lock:
        conn.execute(sql)
    logger.info("Registered DuckDB view '%s' → %s", table_name, path)


def execute_query(sql: str, params: list | None = None) -> list[dict]:
    """Execute a SQL query and return all rows as dicts.

    Acquires the lock for the duration of the query.
    For aggregation queries on the demo dataset (15k rows) this is fast
    enough that lock contention is not a concern for single-user demos.
    """
    conn = get_duckdb()
    with _lock:
        result = conn.execute(sql, params or [])
        columns = [desc[0] for desc in result.description]
        return [dict(zip(columns, row)) for row in result.fetchall()]


def get_row_count(table_name: str) -> int:
    """Return the exact row count for a registered view."""
    rows = execute_query(f"SELECT COUNT(*) AS n FROM {table_name}")
    return int(rows[0]["n"])
