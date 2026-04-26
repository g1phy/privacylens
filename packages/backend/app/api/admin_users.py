"""
Admin user-management endpoints — Phase B.

Two routes, both ADMIN-only:

    GET  /v1/admin/users   — list users (scoped to caller's tenant)
    POST /v1/admin/users   — create a new user

Design notes:

* Tenant scoping: the listing is filtered to the caller's ``tenant_id``
  so an admin in tenant A cannot enumerate accounts in tenant B. The
  create endpoint forces the new user's ``tenant_id`` to match the
  caller's — admins can't bootstrap accounts into other tenants from
  this surface.
* Password handling: plaintext is accepted in the request body, hashed
  immediately by :func:`app.core.user_repository.create_user`, and
  never echoed back. The 201 response shape deliberately omits the
  hash field entirely.
* Audit emission: every successful create writes a ``user_created``
  audit row via :func:`audit_store.record_query`. We piggyback on the
  existing audit table rather than inventing a parallel store so
  ``GET /v1/audit`` already surfaces these events with no schema
  change. The synthetic ``query_id`` is ``user:<new_user_uuid>`` and
  the fingerprint is a sha256 over ``username|role|tenant`` truncated
  to 16 hex chars — stable enough to dedupe replays in a log scrape.
* Conflict path: a duplicate username returns HTTP 409 with the
  structured ``error: "duplicate_username"`` code so the frontend can
  highlight the right field. The unique-constraint check happens in
  the repository (memory or DB) so both backends produce identical
  status codes.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core import audit_store, user_repository
from app.core.rbac import require_roles
from app.core.roles import ADMIN_ROLES, VALID_ROLES
from app.deps import Identity

logger = logging.getLogger(__name__)

router = APIRouter(tags=["admin-users"])


# ─── Request / response models ───────────────────────────────────────────────


class UserSummary(BaseModel):
    """Sanitised user view returned by the admin endpoints."""

    user_id: str
    username: str
    role: str
    tenant_id: str
    created_at: datetime


class UsersListResponse(BaseModel):
    users: list[UserSummary]


class CreateUserRequest(BaseModel):
    """Body for ``POST /v1/admin/users``.

    Username and password are minimum-length checked at the application
    layer rather than via the DB schema so we can return a structured
    422 the frontend can render against the offending field.
    """

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    role: str = Field(min_length=1, max_length=32)


# ─── Helpers ────────────────────────────────────────────────────────────────


def _to_summary(record: user_repository.UserRecord) -> UserSummary:
    return UserSummary(
        user_id=record.id,
        username=record.username,
        role=record.role,
        tenant_id=record.tenant_id,
        created_at=record.created_at,
    )


def _user_fingerprint(*, username: str, role: str, tenant_id: str) -> str:
    """Stable 16-hex-char fingerprint over ``username|role|tenant``.

    Mirrors the ``dataset_repository._emit_dataset_audit`` style — short
    enough to fit in a grep, stable enough to identify replays of the
    same create operation across audit-log scrapes.
    """
    raw = f"{username}|{role}|{tenant_id}".encode("utf-8")
    return f"user_create:{hashlib.sha256(raw).hexdigest()[:16]}"


def _emit_user_created_audit(
    *,
    new_user: user_repository.UserRecord,
    actor: Identity,
) -> None:
    """Best-effort audit emission for a newly-created user.

    A failure here is logged but does not fail the create — the user
    has already been persisted by the time we reach this code, and
    surfacing an audit-only error to the admin would be confusing.
    """
    try:
        audit_store.record_query(
            query_id=f"user:{new_user.id}",
            dataset_id="",  # not a dataset-scoped event
            epsilon_spent=0.0,
            query_fingerprint=_user_fingerprint(
                username=new_user.username,
                role=new_user.role,
                tenant_id=new_user.tenant_id,
            ),
            attack_flags=[],
            event_type="user_created",
            tenant_id=actor.tenant_id,
            user_id=actor.user_id,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning("user_created audit emission failed: %s", exc)


# ─── Routes ─────────────────────────────────────────────────────────────────


@router.get("/admin/users", response_model=UsersListResponse)
async def list_users_endpoint(
    identity: Identity = Depends(require_roles(*ADMIN_ROLES)),
) -> UsersListResponse:
    """Return every user in the caller's tenant.

    Tenant-scoped on purpose: an ADMIN in tenant A should not see or
    enumerate accounts in tenant B. Cross-tenant administration is a
    separate (and so far un-built) surface.
    """
    records = user_repository.list_users(tenant_id=identity.tenant_id)
    return UsersListResponse(users=[_to_summary(r) for r in records])


def _duplicate_username_response(
    *, username: str, request: Request
) -> JSONResponse:
    """Build the 409 envelope expected by the frontend.

    The app-wide exception handler in :mod:`app.main` would otherwise
    overwrite the ``error`` code based purely on the status (409 isn't
    in its map → "SERVER_ERROR"), so we bypass it by returning a
    JSONResponse directly. The shape still matches ``ErrorResponse``;
    only the code is specialised.
    """
    request_id = getattr(request.state, "request_id", "") or ""
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "error": "duplicate_username",
            "message": f"username '{username}' is already taken",
            "details": {"username": username},
            "request_id": request_id,
        },
    )


@router.post(
    "/admin/users",
    response_model=UserSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_user_endpoint(
    body: CreateUserRequest,
    request: Request,
    identity: Identity = Depends(require_roles(*ADMIN_ROLES)),
):
    """Create a user inside the caller's tenant.

    ``role`` must be one of :data:`VALID_ROLES` (case-insensitive). A
    duplicate ``username`` returns 409 with ``error: "duplicate_username"``.
    The new user is always provisioned into the caller's tenant.
    """
    role_upper = body.role.strip().upper()
    if role_upper not in VALID_ROLES:
        # Surfacing 422 (not 400) keeps it consistent with FastAPI's
        # built-in body-validation errors and lets the frontend render
        # against the role field.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"role '{body.role}' is not one of {sorted(VALID_ROLES)}"
            ),
        )

    try:
        new_user = user_repository.create_user(
            username=body.username,
            password=body.password,
            role=role_upper,
            tenant_id=identity.tenant_id,
        )
    except user_repository.DuplicateUsernameError as exc:
        return _duplicate_username_response(
            username=exc.username, request=request
        )
    except user_repository.InvalidRoleError as exc:
        # Defence in depth — VALID_ROLES already gates above, but the
        # repository repeats the check so a future direct caller can't
        # bypass it.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )

    _emit_user_created_audit(new_user=new_user, actor=identity)
    return _to_summary(new_user)
