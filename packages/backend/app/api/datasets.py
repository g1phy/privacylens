"""
Dataset browser endpoints.

GET /v1/datasets               — list all accessible datasets
GET /v1/datasets/{dataset_id}/schema — column metadata + sensitivity bounds

Neither endpoint queries DuckDB or touches the budget ledger.
ε consumed: none.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException

from app.core.dataset_registry import (
    DATASETS,
    get_dataset_schema_response,
    to_dataset_summary,
)
from app.core.rbac import require_roles
from app.core.roles import ALL_ROLES
from app.deps import Identity
from app.models.schemas import DatasetSchemaResponse, DatasetsResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["datasets"])


@router.get("/datasets", response_model=DatasetsResponse)
async def list_datasets(
    _identity: Identity = Depends(require_roles(*ALL_ROLES)),
) -> DatasetsResponse:
    """Return metadata for every dataset the current user can access.

    In the v1 MVP every authenticated user sees all registered datasets.
    Dataset-level access control is a v2 feature.

    Archived datasets (``archived_at`` set) are filtered out so the
    frontend dataset picker doesn't surface them, but the underlying
    rows are preserved for historical audit lookups.
    """
    summaries = [
        to_dataset_summary(cfg)
        for cfg in DATASETS.values()
        if cfg.archived_at is None
    ]
    logger.debug("Returning %d datasets", len(summaries))
    return DatasetsResponse(datasets=summaries)


@router.get("/datasets/{dataset_id}/schema", response_model=DatasetSchemaResponse)
async def get_dataset_schema(
    dataset_id: str,
    _identity: Identity = Depends(require_roles(*ALL_ROLES)),
) -> DatasetSchemaResponse:
    """Return column definitions, bounds, and allowed aggregations.

    Used by the query builder for autocompletion and sensitivity hints.
    Returns 404 if the dataset_id is not registered, or if it has been
    archived (we treat archived as "no longer publicly addressable").
    """
    cfg = DATASETS.get(dataset_id)
    if cfg is None or cfg.archived_at is not None:
        raise HTTPException(
            status_code=404,
            detail=f"Dataset '{dataset_id}' not found.",
        )
    return get_dataset_schema_response(cfg)
