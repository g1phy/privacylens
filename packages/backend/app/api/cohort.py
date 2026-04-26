"""POST /v1/queries/preview-cohort — DP cohort explorer (Part 4).

Charges a fixed epsilon of 0.1 from the dataset budget.
Applies Laplace noise to group counts and suppresses small groups.
"""
from __future__ import annotations

import uuid
from typing import Union

import numpy as np
from fastapi import APIRouter, Depends, HTTPException

from app.core import metrics as app_metrics
from app.core.budget.ledger import (
    BudgetExhaustedError,
    commit,
    get_snapshot,
    reserve,
    rollback,
)
from app.core.dataset_registry import DATASETS, ColumnConfig
from app.core.duckdb_conn import get_duckdb
from app.core.dp_engine.suppression import should_suppress
from app.core.rbac import require_query_access
from app.deps import Identity
from app.models.schemas import (
    BudgetScopeDetail,
    BudgetSnapshot,
    CohortGroupResult,
    CohortPreviewRequest,
    CohortPreviewResponse,
    DatasetBudget,
    FilterClause,
)

router = APIRouter(tags=["queries"])

# Fixed epsilon for cohort preview (small exploration cost)
_PREVIEW_EPSILON = 0.1
_MIN_GROUP_SIZE = 5


def _fmt_value(value: Union[str, int, float, None], col: ColumnConfig) -> str:
    """Format a scalar value for safe SQL embedding."""
    if value is None:
        return "NULL"
    if col.type in ("categorical", "text"):
        escaped = str(value).replace("'", "''")
        return f"'{escaped}'"
    return str(float(value))


def _build_where_sql(filters: list[FilterClause], col_map: dict[str, ColumnConfig]) -> str:
    """Convert FilterClause list to a SQL WHERE fragment.

    Raises ValueError for unknown columns or operators.
    """
    parts: list[str] = []
    op_map = {
        "eq": "=",
        "neq": "!=",
        "lt": "<",
        "lte": "<=",
        "gt": ">",
        "gte": ">=",
    }
    for f in filters:
        if f.column not in col_map:
            raise ValueError(f"Unknown column in filter: '{f.column}'")
        col = col_map[f.column]

        if f.op in op_map:
            parts.append(f"{f.column} {op_map[f.op]} {_fmt_value(f.value, col)}")
        elif f.op == "in":
            if not f.values:
                raise ValueError(f"'in' filter for '{f.column}' requires 'values' list")
            vals = ", ".join(_fmt_value(v, col) for v in f.values)
            parts.append(f"{f.column} IN ({vals})")
        elif f.op == "between":
            if f.min is None or f.max is None:
                raise ValueError(f"'between' filter for '{f.column}' requires 'min' and 'max'")
            parts.append(f"{f.column} BETWEEN {_fmt_value(f.min, col)} AND {_fmt_value(f.max, col)}")
        else:
            raise ValueError(f"Unsupported filter operator: '{f.op}'")

    return " AND ".join(parts)


def _build_budget_snapshot(tenant_id: str, user_id: str) -> BudgetSnapshot:
    raw = get_snapshot(tenant_id, user_id)
    g = raw["global"]
    global_scope = BudgetScopeDetail(
        total=g["total"],
        consumed=g["consumed"],
        reserved=g["reserved"],
        remaining=g["remaining"],
    )
    datasets = [
        DatasetBudget(
            dataset_id=d["dataset_id"],
            total=d["total"],
            consumed=d["consumed"],
            reserved=d["reserved"],
            remaining=d["remaining"],
        )
        for d in raw["datasets"]
    ]
    return BudgetSnapshot(
        **{"global": global_scope},
        datasets=datasets,
        budget_exhausted=raw["budget_exhausted"],
    )


@router.post("/queries/preview-cohort", response_model=CohortPreviewResponse)
async def preview_cohort(
    body: CohortPreviewRequest,
    identity: Identity = Depends(require_query_access),
) -> CohortPreviewResponse:
    """Return DP-noised cohort size breakdown for a filter + group-by combination."""
    cfg = DATASETS.get(body.dataset_id)
    if cfg is None:
        raise HTTPException(status_code=400, detail=f"Dataset '{body.dataset_id}' not found")

    col_map = {c.name: c for c in cfg.columns}

    # Validate group_by columns
    for col in body.group_by:
        if col not in col_map:
            raise HTTPException(status_code=422, detail=f"Unknown group_by column: '{col}'")

    # Build SQL
    try:
        where_fragment = _build_where_sql(body.filters, col_map)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if body.group_by:
        group_cols = ", ".join(body.group_by)
        select_cols = f"{group_cols}, COUNT(*) AS _cnt"
        group_clause = f"GROUP BY {group_cols}"
    else:
        select_cols = "COUNT(*) AS _cnt"
        group_clause = ""

    where_clause = f"WHERE {where_fragment}" if where_fragment else ""
    sql = f"SELECT {select_cols} FROM {cfg.table_name} {where_clause} {group_clause}".strip()

    # Reserve budget against the caller's ledger row
    query_id = str(uuid.uuid4())
    try:
        reserve(
            identity.tenant_id,
            identity.user_id,
            body.dataset_id,
            query_id,
            _PREVIEW_EPSILON,
        )
    except BudgetExhaustedError as exc:
        app_metrics.QUERIES_TOTAL.labels(status="rejected").inc()
        raise HTTPException(status_code=402, detail=str(exc)) from exc

    try:
        conn = get_duckdb()
        rows = conn.execute(sql).fetchall()
        col_names = [desc[0] for desc in conn.description]  # type: ignore[union-attr]
    except Exception as exc:
        rollback(query_id)
        app_metrics.QUERIES_TOTAL.labels(status="failed").inc()
        raise HTTPException(status_code=400, detail=f"Query execution failed: {exc}") from exc

    commit(query_id, _PREVIEW_EPSILON)
    app_metrics.QUERIES_TOTAL.labels(status="completed").inc()
    app_metrics.EPSILON_SPENT_TOTAL.inc(_PREVIEW_EPSILON)

    # Apply DP noise and suppression
    rng = np.random.default_rng()
    group_results: list[CohortGroupResult] = []
    total_noisy = 0

    for row in rows:
        row_dict = dict(zip(col_names, row))
        true_count = int(row_dict["_cnt"])
        suppressed = should_suppress(true_count, _MIN_GROUP_SIZE, rng)

        # Noisy count (Laplace, sensitivity=1, epsilon=_PREVIEW_EPSILON)
        noise_scale = 1.0 / _PREVIEW_EPSILON
        noisy_count = max(0, int(round(true_count + rng.laplace(0.0, noise_scale))))

        group_key = {k: row_dict[k] for k in body.group_by if k in row_dict}

        if suppressed:
            group_results.append(
                CohortGroupResult(
                    group_key=group_key,
                    approximate_count=0,
                    at_risk_of_suppression=True,
                )
            )
        else:
            group_results.append(
                CohortGroupResult(
                    group_key=group_key,
                    approximate_count=noisy_count,
                    at_risk_of_suppression=noisy_count < _MIN_GROUP_SIZE * 2,
                )
            )
            total_noisy += noisy_count

    budget_after = _build_budget_snapshot(identity.tenant_id, identity.user_id)

    return CohortPreviewResponse(
        approximate_total_rows=total_noisy,
        groups=group_results,
        epsilon_spent=_PREVIEW_EPSILON,
        budget_after=budget_after,
    )
