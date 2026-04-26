"""
FastAPI dependency providers.

Identity resolution has two modes, selected by the ``AUTH_DEV_MODE`` setting:

    AUTH_DEV_MODE=false (production default)
        Every protected request must carry ``Authorization: Bearer <JWT>``.
        Decoded claims populate Identity; absent/invalid tokens → HTTP 401.

    AUTH_DEV_MODE=true  (local dev, tests, demos)
        Identity is resolved from ``X-User-Id`` / ``X-Tenant-Id`` request
        headers, defaulting to ``anonymous`` / ``default`` if omitted. This
        preserves the pre-JWT developer ergonomics (curl, Playwright, seed
        scripts) without sacrificing production safety.

DB session:
  FastAPI dependency form of ``app.core.db.get_db``; yields a SQLAlchemy
  Session that the caller is responsible for committing.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

import duckdb
import redis.asyncio as aioredis
from fastapi import Header, HTTPException, status
from sqlalchemy.orm import Session

from app.config import settings
from app.core import redis_client
from app.core.auth import InvalidTokenError, decode_access_token
from app.core.db import get_db as _get_db
from app.core.duckdb_conn import get_duckdb
from app.core.roles import ROLE_ANALYST, VALID_ROLES


DEFAULT_TENANT_ID = "default"
DEFAULT_USER_ID = "anonymous"
# Dev-mode default: ANALYST preserves pre-RBAC behavior for callers that
# don't send X-Role (existing tests, curl, Playwright flows). RBAC tests
# flip this explicitly via the X-Role header.
DEFAULT_ROLE = ROLE_ANALYST


@dataclass(frozen=True)
class Identity:
    tenant_id: str
    user_id: str
    role: str = DEFAULT_ROLE


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _normalise_role(raw: str | None) -> str:
    """Coerce a role claim/header to a known role constant.

    Unknown values fall through to ``DEFAULT_ROLE`` so a stray label in
    a JWT never silently grants elevated access — the guard will then
    reject the request against admin/auditor-only endpoints.
    """
    if not raw:
        return DEFAULT_ROLE
    normalised = raw.strip().upper()
    return normalised if normalised in VALID_ROLES else DEFAULT_ROLE


def get_current_identity(
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
    x_role: str | None = Header(default=None, alias="X-Role"),
) -> Identity:
    """Resolve the caller's identity.

    Enforces Bearer-JWT auth when ``AUTH_DEV_MODE`` is disabled (production
    default). Falls back to the legacy header-based identity when
    ``AUTH_DEV_MODE`` is enabled so tests and local dev keep working.
    """
    if not settings.auth_dev_mode:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise _unauthorized("Missing Bearer token")
        token = authorization.split(" ", 1)[1].strip()
        if not token:
            raise _unauthorized("Missing Bearer token")
        try:
            claims = decode_access_token(token)
        except InvalidTokenError as exc:
            raise _unauthorized(f"Invalid token: {exc}") from exc

        user_id = claims.get("sub")
        tenant_id = claims.get("tenant_id")
        if not user_id or not tenant_id:
            raise _unauthorized("Token missing required claims")
        return Identity(
            tenant_id=str(tenant_id),
            user_id=str(user_id),
            role=_normalise_role(claims.get("role")),
        )

    return Identity(
        tenant_id=(x_tenant_id or DEFAULT_TENANT_ID),
        user_id=(x_user_id or DEFAULT_USER_ID),
        role=_normalise_role(x_role),
    )


def get_duckdb_conn() -> duckdb.DuckDBPyConnection:
    """Return the shared in-process DuckDB connection."""
    return get_duckdb()


def get_db() -> Iterator[Session]:
    """FastAPI dependency that yields a SQLAlchemy session."""
    yield from _get_db()


async def get_redis() -> aioredis.Redis | None:
    """FastAPI dependency — returns the live Redis client or ``None``.

    Callers must handle ``None`` by falling back to in-process state. This
    keeps the API runnable without Redis in tests and single-replica dev.
    """
    return redis_client.get_client()
