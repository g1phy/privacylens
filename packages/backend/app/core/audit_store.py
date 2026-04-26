"""
Audit log and query result store with pluggable storage backend.

Two backends implement the same public interface:
  * _DbBackend     — PostgreSQL (audit_log + query_results tables). Durable.
  * _MemoryBackend — in-process deque + dict. Used by tests and lightweight
                     local runs (STORAGE_BACKEND=memory).

Selection happens at import time via `settings.storage_backend`.

Public API (unchanged signatures, plus new optional tenant/user params that
default to "default"/"anonymous" so existing callers keep working):

    record_query(*, query_id, dataset_id, epsilon_spent,
                 query_fingerprint, attack_flags,
                 event_type="query_completed",
                 tenant_id="default", user_id="anonymous") -> AuditEntry
    store_result(query_id, envelope, *, tenant_id=..., user_id=..., dataset_id=...)
    get_result(query_id) -> QueryResultEnvelope | None
    get_entries(limit=50, cursor=None, *, tenant_id=None, user_id=None)
        -> tuple[list[AuditEntry], str | None]
    reset_for_testing()
"""
from __future__ import annotations

import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Optional, Protocol

from sqlalchemy import delete, desc, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.core.db import db_session
from app.models.db import AuditLog as AuditLogRow
from app.models.db import QueryResultRow
from app.models.schemas import AttackFlag, AuditEntry, QueryResultEnvelope


# ──────────────────────────────────────────────────────────────────────────────
# Backend protocol
# ──────────────────────────────────────────────────────────────────────────────


def _entry_in_range(
    entry: AuditEntry,
    from_dt: Optional[datetime],
    to_dt: Optional[datetime],
) -> bool:
    """Return True if entry.timestamp falls within [from_dt, to_dt].

    AuditEntry.timestamp is an ISO-8601 string (with timezone) because it
    has to be JSON-serializable. We parse it once here. A malformed string
    fails closed — it is dropped from the report window rather than
    crashing the aggregator.
    """
    try:
        ts = datetime.fromisoformat(entry.timestamp)
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if from_dt is not None and ts < from_dt:
        return False
    if to_dt is not None and ts > to_dt:
        return False
    return True


class _Backend(Protocol):
    def record_query(
        self,
        *,
        query_id: str,
        dataset_id: str,
        epsilon_spent: float,
        query_fingerprint: str,
        attack_flags: list[AttackFlag],
        event_type: str,
        tenant_id: str,
        user_id: str,
    ) -> AuditEntry: ...

    def store_result(
        self,
        query_id: str,
        envelope: QueryResultEnvelope,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
    ) -> None: ...

    def get_result(self, query_id: str) -> Optional[QueryResultEnvelope]: ...

    def get_entries(
        self,
        limit: int,
        cursor: Optional[str],
        *,
        tenant_id: Optional[str],
        user_id: Optional[str],
    ) -> tuple[list[AuditEntry], Optional[str]]: ...

    def list_for_report(
        self,
        *,
        tenant_id: str,
        user_id: Optional[str],
        dataset_id: Optional[str],
        from_dt: Optional[datetime],
        to_dt: Optional[datetime],
        limit: int,
    ) -> tuple[list[tuple[str, AuditEntry]], bool]: ...

    def reset_for_testing(self) -> None: ...


# ──────────────────────────────────────────────────────────────────────────────
# In-memory backend
# ──────────────────────────────────────────────────────────────────────────────


class _MemoryBackend:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # newest appended at the end, auto-capped to 500 entries
        self._log: deque[tuple[str, str, AuditEntry]] = deque(maxlen=500)
        self._results: dict[str, QueryResultEnvelope] = {}

    def record_query(
        self,
        *,
        query_id: str,
        dataset_id: str,
        epsilon_spent: float,
        query_fingerprint: str,
        attack_flags: list[AttackFlag],
        event_type: str,
        tenant_id: str,
        user_id: str,
    ) -> AuditEntry:
        entry = AuditEntry(
            event_id=str(uuid.uuid4()),
            timestamp=datetime.now(timezone.utc).isoformat(),
            event_type=event_type,
            query_id=query_id,
            dataset_id=dataset_id,
            epsilon_spent=epsilon_spent,
            query_fingerprint=query_fingerprint,
            attack_flags=attack_flags,
        )
        with self._lock:
            self._log.append((tenant_id, user_id, entry))
        return entry

    def store_result(
        self,
        query_id: str,
        envelope: QueryResultEnvelope,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
    ) -> None:
        with self._lock:
            self._results[query_id] = envelope

    def get_result(self, query_id: str) -> Optional[QueryResultEnvelope]:
        with self._lock:
            return self._results.get(query_id)

    def get_entries(
        self,
        limit: int,
        cursor: Optional[str],
        *,
        tenant_id: Optional[str],
        user_id: Optional[str],
    ) -> tuple[list[AuditEntry], Optional[str]]:
        with self._lock:
            if tenant_id is None or user_id is None:
                filtered = [e for (_t, _u, e) in self._log]
            else:
                filtered = [
                    e
                    for (t, u, e) in self._log
                    if t == tenant_id and u == user_id
                ]
            all_entries = list(reversed(filtered))  # newest first
            total = len(all_entries)

        start = 0
        if cursor:
            try:
                start = int(cursor)
            except ValueError:
                start = 0

        page = all_entries[start : start + limit]
        next_cursor = str(start + limit) if (start + limit) < total else None
        return page, next_cursor

    def list_for_report(
        self,
        *,
        tenant_id: str,
        user_id: Optional[str],
        dataset_id: Optional[str],
        from_dt: Optional[datetime],
        to_dt: Optional[datetime],
        limit: int,
    ) -> tuple[list[tuple[str, AuditEntry]], bool]:
        with self._lock:
            rows = [
                (u, e) for (t, u, e) in self._log if t == tenant_id
            ]
        if user_id is not None:
            rows = [(u, e) for (u, e) in rows if u == user_id]
        if dataset_id is not None:
            rows = [(u, e) for (u, e) in rows if e.dataset_id == dataset_id]
        if from_dt is not None or to_dt is not None:
            rows = [
                (u, e) for (u, e) in rows
                if _entry_in_range(e, from_dt, to_dt)
            ]
        # Newest first, then truncate at limit+1 to detect overflow.
        rows = list(reversed(rows))
        truncated = len(rows) > limit
        return rows[:limit], truncated

    def reset_for_testing(self) -> None:
        with self._lock:
            self._log.clear()
            self._results.clear()


# ──────────────────────────────────────────────────────────────────────────────
# PostgreSQL backend
# ──────────────────────────────────────────────────────────────────────────────


class _DbBackend:
    def record_query(
        self,
        *,
        query_id: str,
        dataset_id: str,
        epsilon_spent: float,
        query_fingerprint: str,
        attack_flags: list[AttackFlag],
        event_type: str,
        tenant_id: str,
        user_id: str,
    ) -> AuditEntry:
        event_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        flags_json = [f.model_dump() for f in attack_flags]
        with db_session() as s:
            s.add(
                AuditLogRow(
                    id=uuid.uuid4(),
                    event_id=event_id,
                    timestamp=now,
                    event_type=event_type,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    query_id=query_id,
                    dataset_id=dataset_id,
                    epsilon_spent=epsilon_spent,
                    query_fingerprint=query_fingerprint,
                    attack_flags=flags_json,
                    sql_text=None,
                    metadata_={},
                )
            )
        return AuditEntry(
            event_id=event_id,
            timestamp=now.isoformat(),
            event_type=event_type,
            query_id=query_id,
            dataset_id=dataset_id,
            epsilon_spent=epsilon_spent,
            query_fingerprint=query_fingerprint,
            attack_flags=attack_flags,
        )

    def store_result(
        self,
        query_id: str,
        envelope: QueryResultEnvelope,
        *,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
    ) -> None:
        payload = envelope.model_dump(mode="json", by_alias=True)
        with db_session() as s:
            stmt = (
                pg_insert(QueryResultRow)
                .values(
                    query_id=query_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    dataset_id=dataset_id,
                    envelope=payload,
                )
                .on_conflict_do_update(
                    index_elements=["query_id"],
                    set_={
                        "envelope": payload,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "dataset_id": dataset_id,
                    },
                )
            )
            s.execute(stmt)

    def get_result(self, query_id: str) -> Optional[QueryResultEnvelope]:
        with db_session() as s:
            row = s.scalar(
                select(QueryResultRow).where(QueryResultRow.query_id == query_id)
            )
            if row is None:
                return None
            return QueryResultEnvelope.model_validate(row.envelope)

    def get_entries(
        self,
        limit: int,
        cursor: Optional[str],
        *,
        tenant_id: Optional[str],
        user_id: Optional[str],
    ) -> tuple[list[AuditEntry], Optional[str]]:
        start = 0
        if cursor:
            try:
                start = max(0, int(cursor))
            except ValueError:
                start = 0

        with db_session() as s:
            stmt = select(AuditLogRow)
            if tenant_id is not None and user_id is not None:
                stmt = stmt.where(
                    AuditLogRow.tenant_id == tenant_id,
                    AuditLogRow.user_id == user_id,
                )
            stmt = stmt.order_by(desc(AuditLogRow.timestamp))
            # Fetch one extra row to determine whether another page exists.
            rows = list(
                s.scalars(stmt.offset(start).limit(limit + 1))
            )

        has_more = len(rows) > limit
        rows = rows[:limit]
        entries = [
            AuditEntry(
                event_id=r.event_id,
                timestamp=r.timestamp.isoformat(),
                event_type=r.event_type,
                query_id=r.query_id,
                dataset_id=r.dataset_id,
                epsilon_spent=float(r.epsilon_spent),
                query_fingerprint=r.query_fingerprint,
                attack_flags=[AttackFlag.model_validate(f) for f in (r.attack_flags or [])],
            )
            for r in rows
        ]
        next_cursor = str(start + limit) if has_more else None
        return entries, next_cursor

    def list_for_report(
        self,
        *,
        tenant_id: str,
        user_id: Optional[str],
        dataset_id: Optional[str],
        from_dt: Optional[datetime],
        to_dt: Optional[datetime],
        limit: int,
    ) -> tuple[list[tuple[str, AuditEntry]], bool]:
        with db_session() as s:
            stmt = select(AuditLogRow).where(AuditLogRow.tenant_id == tenant_id)
            if user_id is not None:
                stmt = stmt.where(AuditLogRow.user_id == user_id)
            if dataset_id is not None:
                stmt = stmt.where(AuditLogRow.dataset_id == dataset_id)
            if from_dt is not None:
                stmt = stmt.where(AuditLogRow.timestamp >= from_dt)
            if to_dt is not None:
                stmt = stmt.where(AuditLogRow.timestamp <= to_dt)
            stmt = stmt.order_by(desc(AuditLogRow.timestamp))
            # +1 so the caller can detect an overflow cleanly.
            rows = list(s.scalars(stmt.limit(limit + 1)))
        truncated = len(rows) > limit
        rows = rows[:limit]
        return (
            [
                (
                    r.user_id,
                    AuditEntry(
                        event_id=r.event_id,
                        timestamp=r.timestamp.isoformat(),
                        event_type=r.event_type,
                        query_id=r.query_id,
                        dataset_id=r.dataset_id,
                        epsilon_spent=float(r.epsilon_spent),
                        query_fingerprint=r.query_fingerprint,
                        attack_flags=[
                            AttackFlag.model_validate(f)
                            for f in (r.attack_flags or [])
                        ],
                    ),
                )
                for r in rows
            ],
            truncated,
        )

    def reset_for_testing(self) -> None:
        with db_session() as s:
            s.execute(delete(AuditLogRow))
            s.execute(delete(QueryResultRow))


# ──────────────────────────────────────────────────────────────────────────────
# Backend selection
# ──────────────────────────────────────────────────────────────────────────────


def _select_backend() -> _Backend:
    if settings.storage_backend == "memory":
        return _MemoryBackend()
    return _DbBackend()


_BACKEND: _Backend = _select_backend()


# ──────────────────────────────────────────────────────────────────────────────
# Public API (backward-compatible signatures)
# ──────────────────────────────────────────────────────────────────────────────


def record_query(
    *,
    query_id: str,
    dataset_id: str,
    epsilon_spent: float,
    query_fingerprint: str,
    attack_flags: list[AttackFlag],
    event_type: str = "query_completed",
    tenant_id: str = "default",
    user_id: str = "anonymous",
) -> AuditEntry:
    return _BACKEND.record_query(
        query_id=query_id,
        dataset_id=dataset_id,
        epsilon_spent=epsilon_spent,
        query_fingerprint=query_fingerprint,
        attack_flags=attack_flags,
        event_type=event_type,
        tenant_id=tenant_id,
        user_id=user_id,
    )


def store_result(
    query_id: str,
    envelope: QueryResultEnvelope,
    *,
    tenant_id: str = "default",
    user_id: str = "anonymous",
    dataset_id: str = "",
) -> None:
    _BACKEND.store_result(
        query_id,
        envelope,
        tenant_id=tenant_id,
        user_id=user_id,
        dataset_id=dataset_id,
    )


def get_result(query_id: str) -> Optional[QueryResultEnvelope]:
    return _BACKEND.get_result(query_id)


def get_entries(
    limit: int = 50,
    cursor: Optional[str] = None,
    *,
    tenant_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> tuple[list[AuditEntry], Optional[str]]:
    """Return (page, next_cursor). Newest-first.

    When tenant_id/user_id are provided, entries are scoped to that caller.
    When both are None, all entries are returned (used by tests that don't
    assert on user scoping).
    """
    return _BACKEND.get_entries(
        limit, cursor, tenant_id=tenant_id, user_id=user_id
    )


def list_for_report(
    *,
    tenant_id: str,
    user_id: Optional[str] = None,
    dataset_id: Optional[str] = None,
    from_dt: Optional[datetime] = None,
    to_dt: Optional[datetime] = None,
    limit: int = 2000,
) -> tuple[list[tuple[str, AuditEntry]], bool]:
    """Phase 3h — fetch audit entries for a report window.

    Always tenant-scoped. Optional filters narrow the result set further.
    Returns ``(rows, truncated)`` where ``rows`` is ``[(user_id, entry)]``
    newest-first and ``truncated`` is True when more than ``limit``
    matching entries existed (caller should surface that to the reader).

    This helper is separate from :func:`get_entries` because the audit
    endpoint is paginated and caller-scoped, whereas the reporting path
    needs a whole-window view under an admin/auditor guard.
    """
    return _BACKEND.list_for_report(
        tenant_id=tenant_id,
        user_id=user_id,
        dataset_id=dataset_id,
        from_dt=from_dt,
        to_dt=to_dt,
        limit=limit,
    )


def reset_for_testing() -> None:
    _BACKEND.reset_for_testing()


def _reset_backend_for_testing() -> None:
    """Re-select backend from current settings."""
    global _BACKEND
    _BACKEND = _select_backend()
