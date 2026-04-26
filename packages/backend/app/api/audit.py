"""
GET /v1/audit         — paginated query history (scoped to the caller)
GET /v1/queries/{id}  — fetch a completed (or pending) query result by ID
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.core import audit_store
from app.core.rbac import require_roles
from app.core.roles import AUDIT_READ_ROLES
from app.deps import Identity
from app.models.schemas import AuditResponse, QueryResultEnvelope

router = APIRouter(tags=["audit"])


@router.get("/audit", response_model=AuditResponse)
async def get_audit(
    limit: int = 50,
    cursor: str | None = None,
    identity: Identity = Depends(require_roles(*AUDIT_READ_ROLES)),
) -> AuditResponse:
    """Return query history entries newest-first, scoped to the caller."""
    entries, next_cursor = audit_store.get_entries(
        limit=min(limit, 200),
        cursor=cursor,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
    )
    return AuditResponse(entries=entries, total=len(entries), next_cursor=next_cursor)


@router.get("/queries/{query_id}", response_model=QueryResultEnvelope)
async def get_query(
    query_id: str,
    _identity: Identity = Depends(require_roles(*AUDIT_READ_ROLES)),
) -> QueryResultEnvelope:
    """Fetch a query result by ID. Returns 404 if the ID is unknown."""
    envelope = audit_store.get_result(query_id)
    if envelope is None:
        raise HTTPException(status_code=404, detail=f"Query '{query_id}' not found")
    return envelope
