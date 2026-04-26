"""
Exact-match noisy-answer cache (Phase 3i — "saved queries").

Two backends, same public surface:
  * _DbBackend     — PostgreSQL (table ``query_result_cache``). Durable —
                     survives restarts.
  * _MemoryBackend — in-process dict. Used by tests and STORAGE_BACKEND=memory.

Selection is at import time via ``settings.storage_backend``, matching
:mod:`app.core.audit_store` / :mod:`app.core.budget.ledger`.

Cache identity
──────────────
The fingerprint is a SHA256 over a stable canonicalization of the
request. Any drift in one of the inputs produces a different
fingerprint and therefore a cache miss:

    v1|<tenant>|<user>|<dataset>|<sql>|<mechanism>|<epsilon>|<delta>

Normalization rules:

  * ``epsilon`` is formatted with 9 decimal digits after rounding, so
    mathematically-equal values don't diverge because of binary
    representation (``0.1000000001`` ≠ ``0.1``, but ``0.1`` == ``0.1``).
    Deliberate — caching on requested ε is the user's contract.
  * ``delta`` is normalized the same way; ``None`` becomes ``0``.
  * ``sql`` is passed through verbatim. The SQL parser guarantees the
    caller already saw its own string, and even whitespace changes
    legitimately produce different parsed shapes — we don't attempt
    further normalization here.
  * ``mechanism`` is the REQUESTED value (``auto`` / ``laplace`` /
    ``gaussian``), not the resolved one. Two callers who both say
    ``"auto"`` share the cache. A caller who pins ``"laplace"``
    explicitly gets a separate cache key so an operator flag-flip from
    auto-resolution to a different default can't silently return stale
    answers.

Exclusions
──────────
  * No approximate / similarity matching.
  * No cross-user reuse — analyst A's cached answer is not visible to
    analyst B even for an identical query. Keeps the budget mental
    model per-user.

Concurrency
───────────
:func:`acquire_query_lock` wraps a Redis NX-SET so the first identical
request in a burst computes, caches, and releases the lock, while the
others poll briefly and then hit the fresh cache entry. When Redis is
unavailable the lock is a best-effort no-op — the worst case is that
two concurrent identical queries both run, but neither is double-charged
because each ledger reserve is scoped to its own ``query_id``.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol

from sqlalchemy import and_, delete, select

from app.config import settings
from app.core import redis_client
from app.core.db import db_session
from app.models.db import QueryResultCacheRow
from app.models.schemas import QueryResultEnvelope

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Fingerprint
# ──────────────────────────────────────────────────────────────────────────────

# Bump the prefix to invalidate all existing cache entries after a breaking
# change to the canonicalization. Readers treat entries with a different
# prefix as misses.
_FINGERPRINT_VERSION = "v1"


def _format_float(value: Optional[float]) -> str:
    """Stable float formatting for fingerprint inputs.

    9 fractional digits is below float64 precision but enough to
    distinguish any ε a UI would realistically submit. Trailing zeros
    are preserved so ``0.1`` and ``0.10`` fingerprint identically.
    """
    if value is None:
        return "0.000000000"
    return f"{float(value):.9f}"


def compute_fingerprint(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    sql: str,
    mechanism: str,
    epsilon: float,
    delta: Optional[float],
) -> str:
    """Deterministic fingerprint for cache identity. See module docstring."""
    raw = (
        f"{_FINGERPRINT_VERSION}|{tenant_id}|{user_id}|{dataset_id}|"
        f"{sql}|{mechanism}|{_format_float(epsilon)}|{_format_float(delta)}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ──────────────────────────────────────────────────────────────────────────────
# Backend protocol
# ──────────────────────────────────────────────────────────────────────────────


class _Backend(Protocol):
    def get(
        self,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        fingerprint: str,
    ) -> Optional[tuple[QueryResultEnvelope, datetime]]: ...

    def put(
        self,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        fingerprint: str,
        envelope: QueryResultEnvelope,
        epsilon_spent: float,
        ttl_seconds: int,
    ) -> datetime: ...

    def purge_expired(self, *, now: Optional[datetime] = None) -> int: ...

    def reset_for_testing(self) -> None: ...


# ──────────────────────────────────────────────────────────────────────────────
# In-memory backend
# ──────────────────────────────────────────────────────────────────────────────


class _MemoryBackend:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # key = (tenant, user, dataset, fingerprint) → (envelope, expires_at)
        self._entries: dict[
            tuple[str, str, str, str], tuple[QueryResultEnvelope, datetime]
        ] = {}

    def get(
        self,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        fingerprint: str,
    ) -> Optional[tuple[QueryResultEnvelope, datetime]]:
        key = (tenant_id, user_id, dataset_id, fingerprint)
        now = datetime.now(timezone.utc)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            envelope, expires_at = entry
            if expires_at <= now:
                self._entries.pop(key, None)
                return None
            return envelope, expires_at

    def put(
        self,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        fingerprint: str,
        envelope: QueryResultEnvelope,
        epsilon_spent: float,
        ttl_seconds: int,
    ) -> datetime:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
        key = (tenant_id, user_id, dataset_id, fingerprint)
        with self._lock:
            self._entries[key] = (envelope, expires_at)
        return expires_at

    def purge_expired(self, *, now: Optional[datetime] = None) -> int:
        cutoff = now or datetime.now(timezone.utc)
        with self._lock:
            stale = [k for k, (_e, exp) in self._entries.items() if exp <= cutoff]
            for k in stale:
                self._entries.pop(k, None)
        return len(stale)

    def reset_for_testing(self) -> None:
        with self._lock:
            self._entries.clear()


# ──────────────────────────────────────────────────────────────────────────────
# PostgreSQL backend
# ──────────────────────────────────────────────────────────────────────────────


class _DbBackend:
    def get(
        self,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        fingerprint: str,
    ) -> Optional[tuple[QueryResultEnvelope, datetime]]:
        now = datetime.now(timezone.utc)
        with db_session() as s:
            row = s.scalar(
                select(QueryResultCacheRow).where(
                    and_(
                        QueryResultCacheRow.tenant_id == tenant_id,
                        QueryResultCacheRow.user_id == user_id,
                        QueryResultCacheRow.dataset_id == dataset_id,
                        QueryResultCacheRow.fingerprint == fingerprint,
                    )
                )
            )
            if row is None:
                return None
            expires_at = row.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                # Stale entry — drop it so the caller treats this as a miss
                # and recomputes + recaches a fresh answer under a new TTL.
                s.delete(row)
                return None
            envelope = QueryResultEnvelope.model_validate(row.envelope)
        return envelope, expires_at

    def put(
        self,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        fingerprint: str,
        envelope: QueryResultEnvelope,
        epsilon_spent: float,
        ttl_seconds: int,
    ) -> datetime:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl_seconds)
        payload = envelope.model_dump(mode="json", by_alias=True)
        with db_session() as s:
            existing = s.scalar(
                select(QueryResultCacheRow).where(
                    and_(
                        QueryResultCacheRow.tenant_id == tenant_id,
                        QueryResultCacheRow.user_id == user_id,
                        QueryResultCacheRow.dataset_id == dataset_id,
                        QueryResultCacheRow.fingerprint == fingerprint,
                    )
                )
            )
            if existing is not None:
                existing.envelope = payload
                existing.epsilon_spent = epsilon_spent
                existing.cached_at = now
                existing.expires_at = expires_at
            else:
                s.add(
                    QueryResultCacheRow(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        user_id=user_id,
                        dataset_id=dataset_id,
                        fingerprint=fingerprint,
                        envelope=payload,
                        epsilon_spent=epsilon_spent,
                        cached_at=now,
                        expires_at=expires_at,
                    )
                )
        return expires_at

    def purge_expired(self, *, now: Optional[datetime] = None) -> int:
        cutoff = now or datetime.now(timezone.utc)
        with db_session() as s:
            result = s.execute(
                delete(QueryResultCacheRow).where(
                    QueryResultCacheRow.expires_at <= cutoff
                )
            )
            return int(result.rowcount or 0)

    def reset_for_testing(self) -> None:
        with db_session() as s:
            s.execute(delete(QueryResultCacheRow))


# ──────────────────────────────────────────────────────────────────────────────
# Backend selection
# ──────────────────────────────────────────────────────────────────────────────


def _select_backend() -> _Backend:
    if settings.storage_backend == "memory":
        return _MemoryBackend()
    return _DbBackend()


_BACKEND: _Backend = _select_backend()


# ──────────────────────────────────────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────────────────────────────────────


def get(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    fingerprint: str,
) -> Optional[tuple[QueryResultEnvelope, datetime]]:
    """Return ``(envelope, expires_at)`` on hit, ``None`` otherwise.

    Expired entries are removed during lookup, so a second call after
    expiry reliably misses.
    """
    return _BACKEND.get(
        tenant_id=tenant_id,
        user_id=user_id,
        dataset_id=dataset_id,
        fingerprint=fingerprint,
    )


def put(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    fingerprint: str,
    envelope: QueryResultEnvelope,
    epsilon_spent: float,
    ttl_seconds: Optional[int] = None,
) -> datetime:
    """Store ``envelope`` under the cache identity and return its ``expires_at``."""
    ttl = ttl_seconds if ttl_seconds is not None else settings.query_cache_ttl_seconds
    return _BACKEND.put(
        tenant_id=tenant_id,
        user_id=user_id,
        dataset_id=dataset_id,
        fingerprint=fingerprint,
        envelope=envelope,
        epsilon_spent=epsilon_spent,
        ttl_seconds=ttl,
    )


def purge_expired(*, now: Optional[datetime] = None) -> int:
    """Drop entries whose ``expires_at`` is in the past. Returns count removed."""
    return _BACKEND.purge_expired(now=now)


def reset_for_testing() -> None:
    _BACKEND.reset_for_testing()


def _reset_backend_for_testing() -> None:
    """Re-select backend from current settings (used by storage-swap tests)."""
    global _BACKEND
    _BACKEND = _select_backend()


# ──────────────────────────────────────────────────────────────────────────────
# Redis NX lock (concurrency-safety helper)
# ──────────────────────────────────────────────────────────────────────────────

_LOCK_KEY_PREFIX = f"{redis_client.KEY_PREFIX}qcache-lock:"


def _lock_key(fingerprint: str) -> str:
    return _LOCK_KEY_PREFIX + fingerprint


async def acquire_query_lock(fingerprint: str) -> Optional[str]:
    """Try to acquire an NX lock on ``fingerprint``.

    Returns a lock token on success, or ``None`` if another process holds
    the lock / Redis is unavailable. Callers MUST re-check the cache
    after a ``None`` return before recomputing — the other holder is
    almost certainly about to publish a fresh entry.
    """
    client = redis_client.get_client()
    if client is None:
        return None
    token = secrets.token_hex(16)
    try:
        ok = await client.set(
            _lock_key(fingerprint),
            token,
            nx=True,
            ex=settings.query_cache_lock_ttl_seconds,
        )
    except Exception as exc:
        logger.warning("Redis query-cache lock SET failed (%s)", exc)
        return None
    return token if ok else None


async def release_query_lock(fingerprint: str, token: str) -> None:
    """Release the lock only if this caller still holds it.

    Uses a small Lua script so a stale token (e.g. after TTL expiry +
    lock re-acquisition by another caller) does not delete someone
    else's lock.
    """
    client = redis_client.get_client()
    if client is None:
        return
    lua = (
        "if redis.call('get', KEYS[1]) == ARGV[1] then "
        "return redis.call('del', KEYS[1]) else return 0 end"
    )
    try:
        await client.eval(lua, 1, _lock_key(fingerprint), token)
    except Exception as exc:
        logger.warning("Redis query-cache lock release failed (%s)", exc)


async def wait_for_cache_entry(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    fingerprint: str,
) -> Optional[tuple[QueryResultEnvelope, datetime]]:
    """Poll the cache until an entry appears or the budget runs out.

    Called after :func:`acquire_query_lock` returns ``None``: the other
    holder is expected to publish its answer within the lock TTL. Falls
    back to ``None`` after ``query_cache_lock_poll_attempts`` ticks so
    the caller can proceed without the lock (and accept the rare double
    execution — the ledger's per-query-id reserve still prevents
    double-charging a single caller).
    """
    interval = settings.query_cache_lock_poll_interval_ms / 1000.0
    deadline_attempts = settings.query_cache_lock_poll_attempts
    for _ in range(deadline_attempts):
        await asyncio.sleep(interval)
        hit = get(
            tenant_id=tenant_id,
            user_id=user_id,
            dataset_id=dataset_id,
            fingerprint=fingerprint,
        )
        if hit is not None:
            return hit
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Test-only monotonic clock helpers
# ──────────────────────────────────────────────────────────────────────────────


def _sleep_until_after(expires_at: datetime) -> None:
    """Block until ``expires_at`` is strictly in the past. Test helper only.

    Tests set tiny TTLs (e.g. 1s); this helper avoids flakes from the
    monotonic clock being a hair ahead of the wall clock during the
    first poll.
    """
    while datetime.now(timezone.utc) <= expires_at:
        time.sleep(0.02)
