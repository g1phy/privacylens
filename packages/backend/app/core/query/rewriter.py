"""
SQL rewriter: injects GREATEST/LEAST clamps for SUM/AVG columns
and adds COUNT(*) AS _group_size for per-group suppression checks.

The rewritten SQL is safe to execute against DuckDB (no user-supplied
values are interpolated into the string; all bounds come from the
hardcoded DatasetConfig).

Phase 3e note: MEDIAN / QUANTILE take a different shape — the pipeline
needs the raw clipped sample to run the exponential mechanism, not a
pre-aggregated scalar. ``rewrite_quantile_query`` below produces a
DuckDB ``LIST(GREATEST(L, LEAST(U, col)))`` expression for that case,
and ``rewrite`` rejects mixing quantile/median with other aggregations
or with GROUP BY (narrow, correct, simple — see Phase 3e brief).
"""
from __future__ import annotations

from app.core.dataset_registry import DatasetConfig
from app.core.query.parser import AggExpr, ParsedQuery, QueryParseError

# Public markers used by the pipeline to detect the raw-sample result
# shape produced by ``rewrite_quantile_query``. They are not part of the
# DuckDB grammar; they are column aliases.
QUANTILE_VALUES_SUFFIX = "__values"


def _clamp_expr(col: str, col_min: float, col_max: float) -> str:
    """GREATEST/LEAST clamp — equivalent to CLAMP(col, min, max)."""
    return f"GREATEST({col_min!r}, LEAST({col_max!r}, {col}))"


def _is_quantile_agg(agg: AggExpr) -> bool:
    return agg.func in ("median", "quantile")


def rewrite(parsed: ParsedQuery, cfg: DatasetConfig) -> tuple[str, bool]:
    """Return (rewritten_sql, query_rewritten_flag).

    Dispatches to the scalar-aggregation rewrite (COUNT/SUM/AVG) or the
    quantile-specific rewrite depending on the parsed aggregations.

    Phase 3e rejects:

      * mixing quantile/median with COUNT/SUM/AVG in a single query
        (ambiguous privacy accounting);
      * more than one quantile/median in a single query (would multiply
        the privacy cost unnecessarily in the MVP);
      * GROUP BY + quantile/median (per-group exponential mechanism is
        a future-phase extension);
      * quantile/median on a column without configured bounds.
    """
    quantile_aggs = [a for a in parsed.aggregations if _is_quantile_agg(a)]
    if quantile_aggs:
        if len(parsed.aggregations) != 1:
            raise QueryParseError(
                "MEDIAN / QUANTILE cannot be combined with other "
                "aggregations in the same query"
            )
        if parsed.group_by_cols:
            raise QueryParseError(
                "MEDIAN / QUANTILE do not support GROUP BY in this phase"
            )
        return rewrite_quantile_query(parsed, cfg), True

    col_map = {c.name: c for c in cfg.columns}
    query_rewritten = False

    select_terms: list[str] = ["COUNT(*) AS _group_size"]

    for agg in parsed.aggregations:
        if agg.func == "count":
            select_terms.append(f"COUNT(*) AS {agg.alias}")

        elif agg.func == "sum":
            col = agg.column
            if col is None or col not in col_map:
                raise QueryParseError(f"Unknown column '{col}'")
            cc = col_map[col]
            if cc.configured_min is None or cc.configured_max is None:
                raise QueryParseError(
                    f"Column '{col}' has no configured bounds; cannot apply SUM"
                )
            expr = _clamp_expr(col, cc.configured_min, cc.configured_max)
            select_terms.append(f"SUM({expr}) AS {agg.alias}")
            query_rewritten = True

        elif agg.func == "avg":
            col = agg.column
            if col is None or col not in col_map:
                raise QueryParseError(f"Unknown column '{col}'")
            cc = col_map[col]
            if cc.configured_min is None or cc.configured_max is None:
                raise QueryParseError(
                    f"Column '{col}' has no configured bounds; cannot apply AVG"
                )
            expr = _clamp_expr(col, cc.configured_min, cc.configured_max)
            select_terms.append(f"AVG({expr}) AS {agg.alias}")
            query_rewritten = True

        else:
            raise QueryParseError(f"Unsupported aggregation function: {agg.func}")

    # GROUP BY columns must also appear in SELECT
    for col in parsed.group_by_cols:
        select_terms.append(col)

    sql = f"SELECT {', '.join(select_terms)} FROM {parsed.table_name}"
    if parsed.where_clause:
        sql += f" WHERE {parsed.where_clause}"
    if parsed.group_by_cols:
        sql += f" GROUP BY {', '.join(parsed.group_by_cols)}"

    return sql, query_rewritten


def rewrite_quantile_query(parsed: ParsedQuery, cfg: DatasetConfig) -> str:
    """Rewrite a single MEDIAN / QUANTILE query.

    The DuckDB ``LIST`` aggregate returns all rows in a single list-valued
    result column; the pipeline reads that list, hands it to
    ``exponential_quantile``, and builds a scalar ResultRow. We also
    emit ``_group_size`` so the suppression check still runs on the
    noisy-count side (identical semantics to the scalar path).
    """
    assert len(parsed.aggregations) == 1
    agg = parsed.aggregations[0]
    col = agg.column
    col_map = {c.name: c for c in cfg.columns}
    if col is None or col not in col_map:
        raise QueryParseError(f"Unknown column '{col}'")
    cc = col_map[col]
    if cc.configured_min is None or cc.configured_max is None:
        raise QueryParseError(
            f"Column '{col}' has no configured bounds; cannot apply "
            f"{agg.func.upper()}"
        )
    if cc.type not in ("numeric", "integer"):
        raise QueryParseError(
            f"{agg.func.upper()}({col}) requires a numeric column, "
            f"got type={cc.type!r}"
        )

    clamped = _clamp_expr(col, cc.configured_min, cc.configured_max)
    values_alias = f"{agg.alias}{QUANTILE_VALUES_SUFFIX}"
    select_terms = [
        "COUNT(*) AS _group_size",
        f"LIST({clamped}) AS {values_alias}",
    ]
    sql = f"SELECT {', '.join(select_terms)} FROM {parsed.table_name}"
    if parsed.where_clause:
        sql += f" WHERE {parsed.where_clause}"
    return sql
