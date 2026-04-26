"""
Role-based access control (Phase 2.12).

A single FastAPI dependency factory — ``require_roles(*roles)`` — returns
a dependency that resolves the caller's identity and raises 403 if the
caller's role is not in the allowed set.

Usage at a route declaration::

    from app.core.rbac import require_roles
    from app.core.roles import QUERY_ROLES

    @router.post("/queries")
    async def execute_query(
        body: QueryRequest,
        identity: Identity = Depends(require_roles(*QUERY_ROLES)),
    ):
        ...

The dependency returns the resolved :class:`Identity`, so it composes
with other dependencies (e.g. the rate limiter) that also need the
identity — the caller chains them instead of re-resolving auth.

Why not inline per-route checks? Keeping the guard in one place means
there is exactly one decision site that can emit the ``FORBIDDEN``
error, and every protected endpoint's policy is visible next to its
declaration via the role-group constant it passes in.
"""
from __future__ import annotations

from typing import Callable, Iterable

from fastapi import Depends, HTTPException, status

from app.core.rate_limit import enforce_query_rate_limit
from app.core.roles import QUERY_ROLES, VALID_ROLES
from app.deps import Identity, get_current_identity


def require_roles(*roles: str) -> Callable[[Identity], Identity]:
    """Build a FastAPI dependency that permits only ``roles``.

    Raises ``HTTPException(403)`` if the caller's role is not in the
    allowed set. The resulting 403 is rewritten to the project's
    ``ErrorResponse`` shape by the app-wide exception handler in
    :mod:`app.main`, so callers always see
    ``{"error": "FORBIDDEN", "message": ..., ...}``.
    """
    allowed: frozenset[str] = _coerce_roles(roles)

    def _dep(identity: Identity = Depends(get_current_identity)) -> Identity:
        if identity.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Role '{identity.role}' is not permitted for this "
                    f"action. Required: {sorted(allowed)}."
                ),
            )
        return identity

    return _dep


def _coerce_roles(roles: Iterable[str]) -> frozenset[str]:
    collected = frozenset(str(r).strip().upper() for r in roles if r)
    if not collected:
        # Developer error: an unrestricted guard would be a silent bug.
        raise ValueError("require_roles() needs at least one role")
    unknown = collected - VALID_ROLES
    if unknown:
        raise ValueError(f"unknown role(s): {sorted(unknown)}")
    return collected


# Pre-built guard for query endpoints: role check + rate-limit.
# Instantiated once (module load) so FastAPI's dependency cache treats
# every query endpoint as using the *same* dependency callable — the
# role check and rate-limit increment each run once per request.
_require_query_role = require_roles(*QUERY_ROLES)


async def require_query_access(
    identity: Identity = Depends(_require_query_role),
    _rl: Identity = Depends(enforce_query_rate_limit),
) -> Identity:
    """Combined guard for query-execution endpoints.

    Enforces both the role check (admin + analyst) and the per-minute
    rate limiter. ``enforce_query_rate_limit`` and ``_require_query_role``
    both depend on ``get_current_identity`` — FastAPI's per-request
    dependency cache makes sure identity is resolved exactly once.

    An auditor hitting a query endpoint gets 403; the rate-limit slot
    may still be consumed depending on dependency resolution order,
    which is acceptable — auditors shouldn't be probing these routes
    anyway.
    """
    return identity
