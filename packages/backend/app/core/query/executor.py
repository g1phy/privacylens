"""
Execute a rewritten aggregation SQL string against the shared DuckDB connection.
"""
from __future__ import annotations

from app.core.duckdb_conn import execute_query


def run_sql(sql: str) -> list[dict]:
    """Execute SQL and return all rows as list[dict]."""
    return execute_query(sql)
