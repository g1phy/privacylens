"""
User repository — Phase B admin user management.

Mirrors the design of :mod:`app.core.dataset_repository`: a single module
that knows how to read/write the ``users`` table from PostgreSQL **or**
keep an equivalent dict in process memory, selected by
``settings.storage_backend``.

Why two backends? The login path (``app/api/auth.py``) talks to Postgres
directly and is excluded from the test suite. The Phase B admin endpoints
(``GET/POST /v1/admin/users``) must work under the in-memory backend that
the test suite uses, and must produce identical observable state in both
modes — same hashed-password format, same uniqueness check, same listing
order — so admin-side regressions are caught without spinning up Postgres.

Public API:

    list_users(tenant_id=None) -> list[UserRecord]
    create_user(*, username, password, role, tenant_id) -> UserRecord
        Raises DuplicateUsernameError if ``username`` already exists.
        Raises InvalidRoleError if ``role`` is not in :data:`VALID_ROLES`.

The public surface returns lightweight :class:`UserRecord` dataclasses
rather than ORM rows so the admin endpoint never accidentally serialises
the password hash.
"""
from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.core.auth import hash_password
from app.core.db import db_session
from app.core.roles import VALID_ROLES
from app.models.db import User as UserRow

logger = logging.getLogger(__name__)


# ─── Public types ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class UserRecord:
    """Sanitised view of a user row — never carries the password hash."""

    id: str
    username: str
    role: str
    tenant_id: str
    created_at: datetime


class DuplicateUsernameError(ValueError):
    """Raised by :func:`create_user` when ``username`` already exists.

    The admin endpoint catches this and returns a structured 409 so the
    frontend can render an inline "username taken" error against the
    relevant input rather than a generic toast.
    """

    def __init__(self, username: str) -> None:
        super().__init__(f"username '{username}' is already taken")
        self.username = username


class InvalidRoleError(ValueError):
    """Raised by :func:`create_user` when ``role`` is not a known role.

    A validation failure here is a programming/UX bug rather than a
    runtime error — the frontend already constrains the role select to
    the same enum — but we belt-and-suspenders so a hand-rolled curl
    can't slip an arbitrary string into the ``role`` column.
    """

    def __init__(self, role: str) -> None:
        super().__init__(
            f"role '{role}' is not one of {sorted(VALID_ROLES)}"
        )
        self.role = role


# ─── In-memory backend ───────────────────────────────────────────────────────


_lock = threading.RLock()
_memory_users: dict[str, "_MemoryUser"] = {}


@dataclass
class _MemoryUser:
    """Internal record used by the memory backend.

    Keeps the same shape the DB column set has (id / username / role /
    tenant / created_at + password_hash) so the two backends can share a
    single ``_to_record`` helper.
    """

    id: str
    username: str
    password_hash: str
    role: str
    tenant_id: str
    created_at: datetime


def _to_record(user: "_MemoryUser | UserRow") -> UserRecord:
    """Coerce either backend's row type into the public :class:`UserRecord`."""
    if isinstance(user, _MemoryUser):
        return UserRecord(
            id=user.id,
            username=user.username,
            role=user.role,
            tenant_id=user.tenant_id,
            created_at=user.created_at,
        )
    return UserRecord(
        id=str(user.id),
        username=user.username,
        role=user.role,
        tenant_id=user.tenant_id,
        created_at=user.created_at,
    )


# ─── Public API ──────────────────────────────────────────────────────────────


def _validate_role(role: str) -> str:
    normalised = role.strip().upper()
    if normalised not in VALID_ROLES:
        raise InvalidRoleError(role)
    return normalised


def list_users(tenant_id: Optional[str] = None) -> list[UserRecord]:
    """Return every user, optionally scoped to a single tenant.

    Sorted by ``created_at ASC`` then ``username ASC`` so the admin
    table renders deterministically across reloads. Newest-last ordering
    matches the reading order an admin scanning the page expects (older
    seeded users at the top, freshly-created accounts at the bottom).
    """
    if settings.storage_backend == "memory":
        with _lock:
            users = list(_memory_users.values())
        if tenant_id is not None:
            users = [u for u in users if u.tenant_id == tenant_id]
        users.sort(key=lambda u: (u.created_at, u.username))
        return [_to_record(u) for u in users]

    with db_session() as session:
        stmt = select(UserRow)
        if tenant_id is not None:
            stmt = stmt.where(UserRow.tenant_id == tenant_id)
        stmt = stmt.order_by(UserRow.created_at.asc(), UserRow.username.asc())
        rows = session.execute(stmt).scalars().all()
    return [_to_record(r) for r in rows]


def create_user(
    *,
    username: str,
    password: str,
    role: str,
    tenant_id: str,
) -> UserRecord:
    """Persist a new user and return the sanitised record.

    Hashes ``password`` with :func:`app.core.auth.hash_password` before
    storage so the plaintext never lands in the DB row, the audit log,
    or any return value. Raises :class:`DuplicateUsernameError` if
    ``username`` is already in use, and :class:`InvalidRoleError` if
    ``role`` is not in :data:`VALID_ROLES`.
    """
    role = _validate_role(role)
    username = username.strip()
    if not username:
        raise ValueError("username must be non-empty")
    if not password:
        raise ValueError("password must be non-empty")
    if not tenant_id:
        raise ValueError("tenant_id must be non-empty")

    pw_hash = hash_password(password)
    new_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    if settings.storage_backend == "memory":
        with _lock:
            for u in _memory_users.values():
                if u.username == username:
                    raise DuplicateUsernameError(username)
            mem = _MemoryUser(
                id=str(new_id),
                username=username,
                password_hash=pw_hash,
                role=role,
                tenant_id=tenant_id,
                created_at=now,
            )
            _memory_users[mem.id] = mem
        return _to_record(mem)

    try:
        with db_session() as session:
            row = UserRow(
                id=new_id,
                username=username,
                password_hash=pw_hash,
                role=role,
                tenant_id=tenant_id,
            )
            session.add(row)
            # Flush inside the session so the unique-constraint violation
            # raises here (not on commit) — we need the IntegrityError to
            # propagate as DuplicateUsernameError before the session
            # context manager swallows it as a generic rollback.
            session.flush()
            persisted = _to_record(row)
        return persisted
    except IntegrityError as exc:
        raise DuplicateUsernameError(username) from exc


def reset_for_testing() -> None:
    """Drop the in-process user table so tests start from a clean slate."""
    with _lock:
        _memory_users.clear()
