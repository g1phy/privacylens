"""
Privacy budget ledger with pluggable storage backend.

Two backends implement the same public interface:
  * _DbBackend    — PostgreSQL, row-locked via SELECT ... FOR UPDATE.
                    Survives restarts. Safe under multiple workers per host
                    (single-process / multi-thread safe today; row locks
                    make it future-compatible with multiple replicas).
  * _MemoryBackend — in-process dict + threading.Lock. Used by the test
                    suite and lightweight local runs (STORAGE_BACKEND=memory).
                    State is lost on process restart.

Selection happens once at import time based on `settings.storage_backend`.

Public API (unchanged from the pre-production memory-only version):
    reserve(tenant_id, user_id, dataset_id, query_id, effective_epsilon)
    commit(query_id, epsilon_spent)
    rollback(query_id)
    get_snapshot(tenant_id, user_id) -> dict
    count_committed(tenant_id, user_id) -> int
    reset_for_testing()
    BudgetExhaustedError

Lifecycle per query:
  reserve -> (commit | rollback)

reserve / commit / rollback are idempotent per query_id.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.core.dataset_registry import DATASETS
from app.core.db import db_session
from app.models.db import EpsilonLedger, EpsilonTransaction


class BudgetExhaustedError(Exception):
    """Raised when remaining budget is less than the requested epsilon."""


# ──────────────────────────────────────────────────────────────────────────────
# Backend protocol
# ──────────────────────────────────────────────────────────────────────────────


class _Backend(Protocol):
    def reserve(
        self,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        query_id: str,
        effective_epsilon: float,
        *,
        charge_epsilon: float | None = None,
        accountant_mode: str = "sequential",
        mechanism_type: str = "laplace",
        delta_spent: float = 0.0,
    ) -> None: ...

    def commit(self, query_id: str, epsilon_spent: float) -> None: ...
    def rollback(self, query_id: str) -> None: ...
    def get_snapshot(self, tenant_id: str, user_id: str) -> dict: ...
    def count_committed(self, tenant_id: str, user_id: str) -> int: ...
    def daily_effective_epsilon(
        self,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        day: date,
    ) -> float: ...
    def reap_stale_reservations(
        self,
        max_age_seconds: int,
        *,
        now: datetime | None = None,
    ) -> int: ...
    def reset_for_testing(self) -> None: ...


# ──────────────────────────────────────────────────────────────────────────────
# In-memory backend
# ──────────────────────────────────────────────────────────────────────────────


@dataclass
class _MemTransaction:
    query_id: str
    dataset_id: str
    tenant_id: str
    user_id: str
    reserved_eps: float
    status: str  # RESERVED | COMMITTED | ROLLED_BACK
    # Phase 3c metadata — mirrors the new epsilon_transactions columns so
    # the in-memory backend exposes identical audit detail.
    accountant_mode: str = "sequential"
    mechanism_type: str = "laplace"
    delta_spent: float = 0.0
    effective_epsilon: float = 0.0
    # Phase 3f: governance's daily quota check sums effective_epsilon for
    # all non-ROLLED_BACK txns on the current UTC day. Memory backend mirrors
    # the DB's ``epsilon_transactions.created_at``.
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )


@dataclass
class _MemEntry:
    dataset_id: str
    total_budget: float
    consumed: float = 0.0
    reserved: float = 0.0
    version: int = 0


class _MemoryBackend:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, _MemEntry] = {}
        self._txns: dict[str, _MemTransaction] = {}

    @staticmethod
    def _key(tenant_id: str, user_id: str, dataset_id: str) -> str:
        return f"{tenant_id}:{user_id}:{dataset_id}"

    def _get_or_create(
        self, tenant_id: str, user_id: str, dataset_id: str
    ) -> _MemEntry:
        k = self._key(tenant_id, user_id, dataset_id)
        if k not in self._entries:
            cfg = DATASETS.get(dataset_id)
            total = cfg.epsilon_budget_total if cfg else 10.0
            self._entries[k] = _MemEntry(dataset_id=dataset_id, total_budget=total)
        return self._entries[k]

    def reserve(
        self,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        query_id: str,
        effective_epsilon: float,
        *,
        charge_epsilon: float | None = None,
        accountant_mode: str = "sequential",
        mechanism_type: str = "laplace",
        delta_spent: float = 0.0,
    ) -> None:
        # The ledger charges ``charge_epsilon`` (from the authoritative
        # accountant). When it's omitted the legacy behaviour kicks in —
        # charge equals effective_epsilon, matching pre-Phase-3c.
        charge = (
            float(effective_epsilon) if charge_epsilon is None else float(charge_epsilon)
        )
        with self._lock:
            if query_id in self._txns:
                return
            entry = self._get_or_create(tenant_id, user_id, dataset_id)
            remaining = entry.total_budget - entry.consumed - entry.reserved
            if remaining < charge - 1e-9:
                raise BudgetExhaustedError(
                    f"Budget exhausted for dataset '{dataset_id}': "
                    f"remaining={remaining:.6f}, requested={charge:.6f} "
                    f"(accountant_mode={accountant_mode})"
                )
            entry.reserved += charge
            entry.version += 1
            self._txns[query_id] = _MemTransaction(
                query_id=query_id,
                dataset_id=dataset_id,
                tenant_id=tenant_id,
                user_id=user_id,
                reserved_eps=charge,
                status="RESERVED",
                accountant_mode=accountant_mode,
                mechanism_type=mechanism_type,
                delta_spent=float(delta_spent),
                effective_epsilon=float(effective_epsilon),
            )

    def commit(self, query_id: str, epsilon_spent: float) -> None:
        with self._lock:
            txn = self._txns.get(query_id)
            if txn is None or txn.status != "RESERVED":
                return
            entry = self._get_or_create(txn.tenant_id, txn.user_id, txn.dataset_id)
            entry.reserved = max(0.0, entry.reserved - txn.reserved_eps)
            entry.consumed += epsilon_spent
            entry.version += 1
            txn.status = "COMMITTED"

    def rollback(self, query_id: str) -> None:
        with self._lock:
            txn = self._txns.get(query_id)
            if txn is None or txn.status != "RESERVED":
                return
            entry = self._get_or_create(txn.tenant_id, txn.user_id, txn.dataset_id)
            entry.reserved = max(0.0, entry.reserved - txn.reserved_eps)
            entry.version += 1
            txn.status = "ROLLED_BACK"

    def get_snapshot(self, tenant_id: str, user_id: str) -> dict:
        with self._lock:
            dataset_budgets: list[dict] = []
            all_total = 0.0
            all_consumed = 0.0
            all_reserved = 0.0

            for dataset_id in DATASETS:
                entry = self._get_or_create(tenant_id, user_id, dataset_id)
                remaining = max(
                    0.0, entry.total_budget - entry.consumed - entry.reserved
                )
                all_total += entry.total_budget
                all_consumed += entry.consumed
                all_reserved += entry.reserved
                dataset_budgets.append(
                    {
                        "dataset_id": dataset_id,
                        "total": float(entry.total_budget),
                        "consumed": float(entry.consumed),
                        "reserved": float(entry.reserved),
                        "remaining": remaining,
                    }
                )

            all_remaining = max(0.0, all_total - all_consumed - all_reserved)
            return {
                "global": {
                    "total": all_total,
                    "consumed": all_consumed,
                    "reserved": all_reserved,
                    "remaining": all_remaining,
                },
                "datasets": dataset_budgets,
                "budget_exhausted": all_remaining < 1e-9,
            }

    def count_committed(self, tenant_id: str, user_id: str) -> int:
        with self._lock:
            return sum(
                1
                for t in self._txns.values()
                if t.tenant_id == tenant_id
                and t.user_id == user_id
                and t.status == "COMMITTED"
            )

    def daily_effective_epsilon(
        self,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        day: date,
    ) -> float:
        """Sum of ``effective_epsilon`` for RESERVED / COMMITTED txns whose
        ``created_at`` is on ``day`` (UTC)."""
        with self._lock:
            total = 0.0
            for t in self._txns.values():
                if (
                    t.tenant_id == tenant_id
                    and t.user_id == user_id
                    and t.dataset_id == dataset_id
                    and t.status in ("RESERVED", "COMMITTED")
                    and t.created_at.astimezone(timezone.utc).date() == day
                ):
                    total += float(t.effective_epsilon)
            return total

    def reap_stale_reservations(
        self,
        max_age_seconds: int,
        *,
        now: datetime | None = None,
    ) -> int:
        """Phase 3-stab C4: roll back RESERVED txns older than the threshold.

        A background sweeper calls this periodically to release budget
        stranded by worker crashes between ``reserve`` and
        ``commit`` / ``rollback``. Idempotent — already-committed or
        already-rolled-back rows are ignored.
        """
        cutoff = (now or datetime.now(timezone.utc)) - _seconds_ago(max_age_seconds)
        reaped = 0
        with self._lock:
            for txn in list(self._txns.values()):
                if txn.status != "RESERVED":
                    continue
                created = txn.created_at
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created > cutoff:
                    continue
                entry = self._get_or_create(
                    txn.tenant_id, txn.user_id, txn.dataset_id
                )
                entry.reserved = max(0.0, entry.reserved - txn.reserved_eps)
                entry.version += 1
                txn.status = "ROLLED_BACK"
                reaped += 1
        return reaped

    def reset_for_testing(self) -> None:
        with self._lock:
            self._entries.clear()
            self._txns.clear()


# Helper — avoid importing timedelta into the _Backend Protocol signature.
def _seconds_ago(seconds: int):
    from datetime import timedelta
    return timedelta(seconds=max(0, int(seconds)))


# ──────────────────────────────────────────────────────────────────────────────
# PostgreSQL backend
# ──────────────────────────────────────────────────────────────────────────────


class _DbBackend:
    """PostgreSQL-backed ledger using SELECT ... FOR UPDATE for consistency.

    The epsilon_transactions row-level uniqueness of query_id makes
    reserve/commit/rollback idempotent — any re-entry finds the existing
    txn and no-ops.
    """

    @staticmethod
    def _ensure_ledger_row(
        s,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
    ) -> "EpsilonLedger":
        cfg = DATASETS.get(dataset_id)
        total = float(cfg.epsilon_budget_total) if cfg else 10.0

        stmt = (
            pg_insert(EpsilonLedger)
            .values(
                tenant_id=tenant_id,
                user_id=user_id,
                dataset_id=dataset_id,
                total_budget=total,
                consumed=0,
                reserved=0,
                composition_method="sequential",
                version=0,
            )
            .on_conflict_do_nothing(
                index_elements=["tenant_id", "user_id", "dataset_id"],
            )
        )
        s.execute(stmt)

        entry = s.scalar(
            select(EpsilonLedger)
            .where(
                EpsilonLedger.tenant_id == tenant_id,
                EpsilonLedger.user_id == user_id,
                EpsilonLedger.dataset_id == dataset_id,
            )
            .with_for_update()
        )
        assert entry is not None  # on_conflict_do_nothing guaranteed existence
        return entry

    def reserve(
        self,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        query_id: str,
        effective_epsilon: float,
        *,
        charge_epsilon: float | None = None,
        accountant_mode: str = "sequential",
        mechanism_type: str = "laplace",
        delta_spent: float = 0.0,
    ) -> None:
        charge = (
            float(effective_epsilon) if charge_epsilon is None else float(charge_epsilon)
        )
        with db_session() as s:
            existing = s.scalar(
                select(EpsilonTransaction).where(
                    EpsilonTransaction.query_id == query_id
                )
            )
            if existing is not None:
                return  # idempotent

            entry = self._ensure_ledger_row(s, tenant_id, user_id, dataset_id)
            remaining = (
                float(entry.total_budget)
                - float(entry.consumed)
                - float(entry.reserved)
            )
            if remaining < charge - 1e-9:
                raise BudgetExhaustedError(
                    f"Budget exhausted for dataset '{dataset_id}': "
                    f"remaining={remaining:.6f}, requested={charge:.6f} "
                    f"(accountant_mode={accountant_mode})"
                )
            entry.reserved = float(entry.reserved) + charge
            entry.version = entry.version + 1

            s.add(
                EpsilonTransaction(
                    id=uuid.uuid4(),
                    ledger_id=entry.id,
                    query_id=query_id,
                    requested_epsilon=effective_epsilon,
                    effective_epsilon=charge,
                    epsilon_spent=0,
                    delta_spent=float(delta_spent),
                    status="RESERVED",
                    accountant_mode=accountant_mode,
                    mechanism_type=mechanism_type,
                    from_cache=False,
                )
            )

    def commit(self, query_id: str, epsilon_spent: float) -> None:
        with db_session() as s:
            txn = s.scalar(
                select(EpsilonTransaction)
                .where(EpsilonTransaction.query_id == query_id)
                .with_for_update()
            )
            if txn is None or txn.status != "RESERVED":
                return
            entry = s.scalar(
                select(EpsilonLedger)
                .where(EpsilonLedger.id == txn.ledger_id)
                .with_for_update()
            )
            if entry is None:
                return
            entry.reserved = max(
                0.0, float(entry.reserved) - float(txn.effective_epsilon)
            )
            entry.consumed = float(entry.consumed) + epsilon_spent
            entry.version = entry.version + 1
            txn.status = "COMMITTED"
            txn.epsilon_spent = epsilon_spent
            txn.completed_at = datetime.now(timezone.utc)

    def rollback(self, query_id: str) -> None:
        with db_session() as s:
            txn = s.scalar(
                select(EpsilonTransaction)
                .where(EpsilonTransaction.query_id == query_id)
                .with_for_update()
            )
            if txn is None or txn.status != "RESERVED":
                return
            entry = s.scalar(
                select(EpsilonLedger)
                .where(EpsilonLedger.id == txn.ledger_id)
                .with_for_update()
            )
            if entry is None:
                return
            entry.reserved = max(
                0.0, float(entry.reserved) - float(txn.effective_epsilon)
            )
            entry.version = entry.version + 1
            txn.status = "ROLLED_BACK"
            txn.completed_at = datetime.now(timezone.utc)

    def get_snapshot(self, tenant_id: str, user_id: str) -> dict:
        with db_session() as s:
            existing_rows = {
                row.dataset_id: row
                for row in s.scalars(
                    select(EpsilonLedger).where(
                        EpsilonLedger.tenant_id == tenant_id,
                        EpsilonLedger.user_id == user_id,
                    )
                )
            }

            dataset_budgets: list[dict] = []
            all_total = 0.0
            all_consumed = 0.0
            all_reserved = 0.0

            for dataset_id, cfg in DATASETS.items():
                row = existing_rows.get(dataset_id)
                total = float(cfg.epsilon_budget_total)
                consumed = float(row.consumed) if row else 0.0
                reserved = float(row.reserved) if row else 0.0
                remaining = max(0.0, total - consumed - reserved)

                all_total += total
                all_consumed += consumed
                all_reserved += reserved
                dataset_budgets.append(
                    {
                        "dataset_id": dataset_id,
                        "total": total,
                        "consumed": consumed,
                        "reserved": reserved,
                        "remaining": remaining,
                    }
                )

            all_remaining = max(0.0, all_total - all_consumed - all_reserved)
            return {
                "global": {
                    "total": all_total,
                    "consumed": all_consumed,
                    "reserved": all_reserved,
                    "remaining": all_remaining,
                },
                "datasets": dataset_budgets,
                "budget_exhausted": all_remaining < 1e-9,
            }

    def count_committed(self, tenant_id: str, user_id: str) -> int:
        with db_session() as s:
            return int(
                s.scalar(
                    select(func.count())
                    .select_from(EpsilonTransaction)
                    .join(
                        EpsilonLedger,
                        EpsilonTransaction.ledger_id == EpsilonLedger.id,
                    )
                    .where(
                        EpsilonLedger.tenant_id == tenant_id,
                        EpsilonLedger.user_id == user_id,
                        EpsilonTransaction.status == "COMMITTED",
                    )
                )
                or 0
            )

    def daily_effective_epsilon(
        self,
        tenant_id: str,
        user_id: str,
        dataset_id: str,
        day: date,
    ) -> float:
        day_start = datetime.combine(day, time.min, tzinfo=timezone.utc)
        day_end = datetime.combine(day, time.max, tzinfo=timezone.utc)
        with db_session() as s:
            total = s.scalar(
                select(func.coalesce(func.sum(EpsilonTransaction.effective_epsilon), 0))
                .select_from(EpsilonTransaction)
                .join(
                    EpsilonLedger,
                    EpsilonTransaction.ledger_id == EpsilonLedger.id,
                )
                .where(
                    EpsilonLedger.tenant_id == tenant_id,
                    EpsilonLedger.user_id == user_id,
                    EpsilonLedger.dataset_id == dataset_id,
                    EpsilonTransaction.status.in_(("RESERVED", "COMMITTED")),
                    EpsilonTransaction.created_at >= day_start,
                    EpsilonTransaction.created_at <= day_end,
                )
            )
            return float(total or 0.0)

    def reap_stale_reservations(
        self,
        max_age_seconds: int,
        *,
        now: datetime | None = None,
    ) -> int:
        """Phase 3-stab C4: roll back RESERVED rows older than the threshold.

        Iterates row-locked RESERVED rows whose ``created_at`` is older
        than the cutoff. Each reap mirrors :meth:`rollback` — it moves
        the ledger ``reserved`` counter down, bumps ``version``, and
        flips the txn to ROLLED_BACK. Bounded per call so the sweeper
        never pins a long transaction.
        """
        cutoff = (now or datetime.now(timezone.utc)) - _seconds_ago(max_age_seconds)
        reaped = 0
        with db_session() as s:
            # LIMIT keeps each sweep bounded — repeated invocations
            # eventually drain a large backlog.
            stale_ids = [
                r.id
                for r in s.scalars(
                    select(EpsilonTransaction)
                    .where(
                        EpsilonTransaction.status == "RESERVED",
                        EpsilonTransaction.created_at <= cutoff,
                    )
                    .order_by(EpsilonTransaction.created_at.asc())
                    .limit(1000)
                )
            ]
            for txn_id in stale_ids:
                txn = s.scalar(
                    select(EpsilonTransaction)
                    .where(EpsilonTransaction.id == txn_id)
                    .with_for_update()
                )
                if txn is None or txn.status != "RESERVED":
                    continue
                entry = s.scalar(
                    select(EpsilonLedger)
                    .where(EpsilonLedger.id == txn.ledger_id)
                    .with_for_update()
                )
                if entry is None:
                    continue
                entry.reserved = max(
                    0.0, float(entry.reserved) - float(txn.effective_epsilon)
                )
                entry.version = entry.version + 1
                txn.status = "ROLLED_BACK"
                txn.completed_at = datetime.now(timezone.utc)
                reaped += 1
        return reaped

    def reset_for_testing(self) -> None:
        """Truncate all ledger state. Only call from integration tests."""
        with db_session() as s:
            s.execute(EpsilonTransaction.__table__.delete())
            s.execute(EpsilonLedger.__table__.delete())


# ──────────────────────────────────────────────────────────────────────────────
# Backend selection
# ──────────────────────────────────────────────────────────────────────────────


def _select_backend() -> _Backend:
    if settings.storage_backend == "memory":
        return _MemoryBackend()
    return _DbBackend()


_BACKEND: _Backend = _select_backend()


# ──────────────────────────────────────────────────────────────────────────────
# Public API (unchanged signatures)
# ──────────────────────────────────────────────────────────────────────────────


def reserve(
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
    effective_epsilon: float,
    *,
    charge_epsilon: float | None = None,
    accountant_mode: str = "sequential",
    mechanism_type: str = "laplace",
    delta_spent: float = 0.0,
) -> None:
    """Reserve budget for a query.

    When ``charge_epsilon`` is omitted the ledger charges
    ``effective_epsilon`` directly — identical to the pre-Phase-3c
    contract, so legacy callers (tests, scripts) keep working. The
    Phase-3c authoritative accountant passes an explicit
    ``charge_epsilon`` derived from the selected mode.
    """
    _BACKEND.reserve(
        tenant_id,
        user_id,
        dataset_id,
        query_id,
        effective_epsilon,
        charge_epsilon=charge_epsilon,
        accountant_mode=accountant_mode,
        mechanism_type=mechanism_type,
        delta_spent=delta_spent,
    )


def commit(query_id: str, epsilon_spent: float) -> None:
    _BACKEND.commit(query_id, epsilon_spent)


def rollback(query_id: str) -> None:
    _BACKEND.rollback(query_id)


def get_snapshot(tenant_id: str, user_id: str) -> dict:
    return _BACKEND.get_snapshot(tenant_id, user_id)


def count_committed(tenant_id: str, user_id: str) -> int:
    return _BACKEND.count_committed(tenant_id, user_id)


def daily_effective_epsilon(
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    day: date,
) -> float:
    """Total ``effective_epsilon`` reserved or committed by this user
    against this dataset on ``day`` (UTC). Used by the governance
    daily-quota check. Rolled-back txns are excluded."""
    return _BACKEND.daily_effective_epsilon(tenant_id, user_id, dataset_id, day)


def reap_stale_reservations(
    max_age_seconds: int,
    *,
    now: datetime | None = None,
) -> int:
    """Roll back RESERVED transactions older than ``max_age_seconds``.

    Returns the count of transactions reaped. A background task in
    ``app.main`` calls this periodically so budget stranded by worker
    crashes (reserve succeeded, the commit/rollback never ran) is
    returned to the pool. Safe to call concurrently — each backend
    row-locks what it touches.
    """
    return _BACKEND.reap_stale_reservations(max_age_seconds, now=now)


def reset_for_testing() -> None:
    _BACKEND.reset_for_testing()


def _reset_backend_for_testing() -> None:
    """Re-select backend from current settings. Used when tests flip STORAGE_BACKEND."""
    global _BACKEND
    _BACKEND = _select_backend()
