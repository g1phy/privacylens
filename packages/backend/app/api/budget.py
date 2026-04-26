"""GET /v1/budget — privacy budget status endpoint.

Budget is scoped to the caller identity (tenant_id, user_id) as resolved by
`get_current_identity`. Each caller sees only their own per-dataset state.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.budget.ledger import count_committed, get_snapshot
from app.core.rbac import require_roles
from app.core.roles import BUDGET_ROLES
from app.deps import Identity
from app.models.schemas import (
    BudgetResponse,
    BudgetScopeDetail,
    BudgetSnapshot,
    DatasetBudget,
)

router = APIRouter(tags=["budget"])


@router.get("/budget", response_model=BudgetResponse)
async def get_budget(
    identity: Identity = Depends(require_roles(*BUDGET_ROLES)),
) -> BudgetResponse:
    """Return the current privacy budget state for the caller."""
    raw = get_snapshot(identity.tenant_id, identity.user_id)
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
    budget = BudgetSnapshot(
        **{"global": global_scope},
        datasets=datasets,
        budget_exhausted=raw["budget_exhausted"],
    )

    return BudgetResponse(
        user_id=identity.user_id,
        tenant_id=identity.tenant_id,
        budget=budget,
        composition_method="sequential",
        total_query_count=count_committed(identity.tenant_id, identity.user_id),
    )
