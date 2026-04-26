"""
SQL query parser for the PrivacyLens MVP aggregation subset.

Accepted pattern:
    SELECT [AGG(col) [AS alias],]* [plain_col,]*
    FROM <table>
    [WHERE <condition>]
    [GROUP BY <col> [, <col> ...]]
    [ORDER BY ...]  -- stripped; irrelevant for aggregation

Supported aggregations:
    COUNT(*), SUM(col), AVG(col) / MEAN(col),
    MEDIAN(col), QUANTILE(col, q)   -- q is a numeric literal in (0, 1)

MEDIAN / QUANTILE route to the exponential mechanism (Phase 3e) and are
subject to additional validation downstream: they require numeric
columns with configured bounds, are not combinable with other
aggregations in the same query, and are rejected in grouped queries.
The parser only records the aggregation shape; policy enforcement lives
in ``app.core.dp_engine.pipeline`` and ``app.core.query.rewriter``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class AggExpr:
    func: str           # "count" | "sum" | "avg" | "median" | "quantile"
    column: Optional[str]   # None for COUNT(*)
    alias: str          # SQL alias used in result rows
    q: Optional[float] = None   # filled for "median" (0.5) and "quantile"


@dataclass
class ParsedQuery:
    table_name: str
    aggregations: list[AggExpr]
    group_by_cols: list[str]
    where_clause: Optional[str]
    plain_select_cols: list[str]  # non-aggregated columns in SELECT (GROUP BY dims)


class QueryParseError(ValueError):
    """Raised when the SQL doesn't match the supported MVP subset."""


def _split_select_items(s: str) -> list[str]:
    """Split a SELECT list by commas, respecting parenthesised expressions."""
    items: list[str] = []
    depth = 0
    buf: list[str] = []
    for ch in s:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        items.append("".join(buf).strip())
    return [i for i in items if i]


def parse_sql(sql: str) -> ParsedQuery:
    """Parse an MVP aggregation SQL string.

    Returns a ParsedQuery.
    Raises QueryParseError on unsupported syntax.
    """
    sql = " ".join(sql.split()).rstrip(";").strip()

    # Strip ORDER BY (unused)
    sql = re.sub(r"\s+ORDER\s+BY\s+.+$", "", sql, flags=re.IGNORECASE).strip()

    # Extract GROUP BY
    group_by_cols: list[str] = []
    m = re.search(r"\bGROUP\s+BY\s+(.+)$", sql, re.IGNORECASE)
    if m:
        group_by_cols = [c.strip() for c in m.group(1).split(",")]
        sql = sql[: m.start()].strip()

    # Extract WHERE
    where_clause: Optional[str] = None
    m = re.search(r"\bWHERE\s+(.+)$", sql, re.IGNORECASE)
    if m:
        where_clause = m.group(1).strip()
        sql = sql[: m.start()].strip()

    # Extract FROM <table>
    m = re.search(r"\bFROM\s+(\w+)", sql, re.IGNORECASE)
    if not m:
        raise QueryParseError("Missing FROM clause")
    table_name = m.group(1)
    sql = sql[: m.start()].strip()

    # Remaining: "SELECT ..."
    m = re.match(r"^\s*SELECT\s+(.+)$", sql, re.IGNORECASE | re.DOTALL)
    if not m:
        raise QueryParseError("Missing SELECT clause")

    select_items = _split_select_items(m.group(1))
    aggregations: list[AggExpr] = []
    plain_cols: list[str] = []

    for raw in select_items:
        raw = raw.strip()

        # Extract AS alias
        alias: Optional[str] = None
        am = re.search(r"\bAS\s+(\w+)$", raw, re.IGNORECASE)
        if am:
            alias = am.group(1)
            raw = raw[: am.start()].strip()

        # COUNT(*)
        if re.fullmatch(r"COUNT\s*\(\s*\*\s*\)", raw, re.IGNORECASE):
            aggregations.append(
                AggExpr(func="count", column=None, alias=alias or "count")
            )
            continue

        # SUM(col) / AVG(col)
        am2 = re.fullmatch(r"(SUM|AVG|MEAN)\s*\((\w+)\)", raw, re.IGNORECASE)
        if am2:
            func = am2.group(1).lower()
            if func == "mean":
                func = "avg"
            col = am2.group(2)
            aggregations.append(
                AggExpr(func=func, column=col, alias=alias or f"{func}_{col}")
            )
            continue

        # MEDIAN(col)  → exponential mechanism at q = 0.5
        am3 = re.fullmatch(r"MEDIAN\s*\((\w+)\)", raw, re.IGNORECASE)
        if am3:
            col = am3.group(1)
            aggregations.append(
                AggExpr(
                    func="median",
                    column=col,
                    alias=alias or f"median_{col}",
                    q=0.5,
                )
            )
            continue

        # QUANTILE(col, q)  → exponential mechanism at caller-supplied q
        # q must be a numeric literal in (0, 1). We defer range-checking
        # to the pipeline so the error message can cite the dataset
        # context, but reject obvious syntactic garbage here.
        am4 = re.fullmatch(
            r"QUANTILE\s*\(\s*(\w+)\s*,\s*([0-9]*\.?[0-9]+)\s*\)",
            raw,
            re.IGNORECASE,
        )
        if am4:
            col = am4.group(1)
            try:
                q_val = float(am4.group(2))
            except ValueError as exc:
                raise QueryParseError(
                    f"QUANTILE({col}, …) requires a numeric quantile, "
                    f"got {am4.group(2)!r}"
                ) from exc
            aggregations.append(
                AggExpr(
                    func="quantile",
                    column=col,
                    alias=alias or f"quantile_{col}",
                    q=q_val,
                )
            )
            continue

        # Plain column (GROUP BY dimension)
        plain_cols.append(raw)

    if not aggregations:
        raise QueryParseError(
            "No supported aggregation found. Supported: COUNT(*), "
            "SUM(col), AVG(col), MEDIAN(col), QUANTILE(col, q)"
        )

    return ParsedQuery(
        table_name=table_name,
        aggregations=aggregations,
        group_by_cols=group_by_cols,
        where_clause=where_clause,
        plain_select_cols=plain_cols,
    )
