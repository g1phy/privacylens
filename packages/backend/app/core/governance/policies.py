"""
Policy repository for role-based privacy governance (Phase 3f).

Mirrors :mod:`app.core.dataset_repository`'s dual-backend layout:

  * DB backend — reads/writes ``column_policies`` and ``role_daily_quotas``
    in PostgreSQL. Changes invalidate the in-process cache.
  * Memory backend — in-process dicts. Used by tests and
    ``STORAGE_BACKEND=memory`` dev runs. No DB contact.

The public API is intentionally small: the evaluator reads via
``get_column_policies(dataset_id)`` + ``get_role_daily_quota(...)``;
the admin CLI and tests write via the ``upsert_*`` / ``delete_*``
helpers.

An empty repository is a SAFE DEFAULT: no column_policies row means
"fall through" (column is allowed unless ``dataset_columns.forbidden``
says otherwise, and no per-column ε cap applies); no role_daily_quotas
row means the (dataset, role) has no governance-level daily cap — the
dataset's own ε budget remains the sole ceiling, enforced by the
ledger. Daily quotas are therefore opt-in per (dataset, role).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.core.db import db_session
from app.core.roles import VALID_ROLES
from app.models.db import ColumnPolicy as ColumnPolicyRow
from app.models.db import RoleDailyQuota as RoleDailyQuotaRow

logger = logging.getLogger(__name__)


# ─── Specs (DB-free DTOs used by the evaluator + admin CLI) ─────────────────


@dataclass(frozen=True)
class ColumnPolicySpec:
    dataset_id: str
    role: str
    column_name: str
    allow: bool = True
    max_epsilon_per_query: Optional[float] = None

    def __post_init__(self) -> None:
        if self.role not in VALID_ROLES:
            raise ValueError(
                f"ColumnPolicySpec.role must be one of {sorted(VALID_ROLES)}, "
                f"got {self.role!r}"
            )
        if self.max_epsilon_per_query is not None and self.max_epsilon_per_query <= 0:
            raise ValueError(
                "ColumnPolicySpec.max_epsilon_per_query must be > 0 when set"
            )


@dataclass(frozen=True)
class RoleDailyQuotaSpec:
    dataset_id: str
    role: str
    daily_epsilon: float

    def __post_init__(self) -> None:
        if self.role not in VALID_ROLES:
            raise ValueError(
                f"RoleDailyQuotaSpec.role must be one of {sorted(VALID_ROLES)}, "
                f"got {self.role!r}"
            )
        if self.daily_epsilon < 0:
            raise ValueError(
                "RoleDailyQuotaSpec.daily_epsilon must be >= 0"
            )


# ─── Module-level cache ─────────────────────────────────────────────────────
# Reads are hot-path (every query evaluates at least one column policy).
# Writes go through ``upsert_*`` / ``delete_*`` / ``reset_for_testing`` which
# invalidate the cache.

_lock = threading.RLock()
_column_cache: Optional[dict[tuple[str, str, str], ColumnPolicySpec]] = None
_quota_cache: Optional[dict[tuple[str, str], RoleDailyQuotaSpec]] = None

# Memory-backend stores (only populated when STORAGE_BACKEND=memory).
_mem_columns: dict[tuple[str, str, str], ColumnPolicySpec] = {}
_mem_quotas: dict[tuple[str, str], RoleDailyQuotaSpec] = {}


# ─── Conversion helpers ─────────────────────────────────────────────────────


def _col_row_to_spec(r: ColumnPolicyRow) -> ColumnPolicySpec:
    return ColumnPolicySpec(
        dataset_id=r.dataset_id,
        role=r.role,
        column_name=r.column_name,
        allow=bool(r.allow),
        max_epsilon_per_query=(
            float(r.max_epsilon_per_query)
            if r.max_epsilon_per_query is not None
            else None
        ),
    )


def _quota_row_to_spec(r: RoleDailyQuotaRow) -> RoleDailyQuotaSpec:
    return RoleDailyQuotaSpec(
        dataset_id=r.dataset_id,
        role=r.role,
        daily_epsilon=float(r.daily_epsilon),
    )


# ─── Loading ────────────────────────────────────────────────────────────────


def _load_columns() -> dict[tuple[str, str, str], ColumnPolicySpec]:
    if settings.storage_backend == "memory":
        return dict(_mem_columns)
    with db_session() as s:
        rows = s.execute(select(ColumnPolicyRow)).scalars().all()
    return {
        (r.dataset_id, r.role, r.column_name): _col_row_to_spec(r) for r in rows
    }


def _load_quotas() -> dict[tuple[str, str], RoleDailyQuotaSpec]:
    if settings.storage_backend == "memory":
        return dict(_mem_quotas)
    with db_session() as s:
        rows = s.execute(select(RoleDailyQuotaRow)).scalars().all()
    return {(r.dataset_id, r.role): _quota_row_to_spec(r) for r in rows}


def _columns() -> dict[tuple[str, str, str], ColumnPolicySpec]:
    global _column_cache
    with _lock:
        if _column_cache is None:
            _column_cache = _load_columns()
        return _column_cache


def _quotas() -> dict[tuple[str, str], RoleDailyQuotaSpec]:
    global _quota_cache
    with _lock:
        if _quota_cache is None:
            _quota_cache = _load_quotas()
        return _quota_cache


def _invalidate() -> None:
    global _column_cache, _quota_cache
    with _lock:
        _column_cache = None
        _quota_cache = None


# ─── Public reads (used by evaluator) ───────────────────────────────────────


def get_column_policy(
    dataset_id: str, role: str, column_name: str,
) -> Optional[ColumnPolicySpec]:
    """Return the policy row for (dataset, role, column) or None."""
    return _columns().get((dataset_id, role, column_name))


def list_column_policies(
    dataset_id: Optional[str] = None,
    role: Optional[str] = None,
) -> list[ColumnPolicySpec]:
    rows = list(_columns().values())
    if dataset_id is not None:
        rows = [r for r in rows if r.dataset_id == dataset_id]
    if role is not None:
        rows = [r for r in rows if r.role == role]
    return rows


def get_role_daily_quota(
    dataset_id: str, role: str,
) -> Optional[RoleDailyQuotaSpec]:
    """Return the daily quota row for (dataset, role) or None.

    Absent rows mean "no governance-level daily cap" — the evaluator
    skips the quota check entirely and the dataset's ε budget remains
    the sole ceiling.
    """
    return _quotas().get((dataset_id, role))


def list_role_daily_quotas(
    dataset_id: Optional[str] = None,
) -> list[RoleDailyQuotaSpec]:
    rows = list(_quotas().values())
    if dataset_id is not None:
        rows = [r for r in rows if r.dataset_id == dataset_id]
    return rows


# ─── Writes (admin CLI + tests) ─────────────────────────────────────────────


def upsert_column_policy(spec: ColumnPolicySpec) -> None:
    """Insert or fully replace a column policy row."""
    if settings.storage_backend == "memory":
        with _lock:
            _mem_columns[(spec.dataset_id, spec.role, spec.column_name)] = spec
    else:
        with db_session() as s:
            stmt = pg_insert(ColumnPolicyRow).values(
                dataset_id=spec.dataset_id,
                role=spec.role,
                column_name=spec.column_name,
                allow=spec.allow,
                max_epsilon_per_query=spec.max_epsilon_per_query,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["dataset_id", "role", "column_name"],
                set_={
                    "allow": stmt.excluded.allow,
                    "max_epsilon_per_query": stmt.excluded.max_epsilon_per_query,
                },
            )
            s.execute(stmt)
    _invalidate()


def delete_column_policy(dataset_id: str, role: str, column_name: str) -> bool:
    """Remove one column policy row. Returns True if it existed."""
    if settings.storage_backend == "memory":
        with _lock:
            existed = (
                _mem_columns.pop((dataset_id, role, column_name), None) is not None
            )
    else:
        with db_session() as s:
            result = s.execute(
                sa_delete(ColumnPolicyRow).where(
                    ColumnPolicyRow.dataset_id == dataset_id,
                    ColumnPolicyRow.role == role,
                    ColumnPolicyRow.column_name == column_name,
                )
            )
            existed = (result.rowcount or 0) > 0
    _invalidate()
    return existed


def upsert_role_daily_quota(spec: RoleDailyQuotaSpec) -> None:
    """Insert or fully replace a daily-quota row."""
    if settings.storage_backend == "memory":
        with _lock:
            _mem_quotas[(spec.dataset_id, spec.role)] = spec
    else:
        with db_session() as s:
            stmt = pg_insert(RoleDailyQuotaRow).values(
                dataset_id=spec.dataset_id,
                role=spec.role,
                daily_epsilon=spec.daily_epsilon,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["dataset_id", "role"],
                set_={"daily_epsilon": stmt.excluded.daily_epsilon},
            )
            s.execute(stmt)
    _invalidate()


def delete_role_daily_quota(dataset_id: str, role: str) -> bool:
    if settings.storage_backend == "memory":
        with _lock:
            existed = _mem_quotas.pop((dataset_id, role), None) is not None
    else:
        with db_session() as s:
            result = s.execute(
                sa_delete(RoleDailyQuotaRow).where(
                    RoleDailyQuotaRow.dataset_id == dataset_id,
                    RoleDailyQuotaRow.role == role,
                )
            )
            existed = (result.rowcount or 0) > 0
    _invalidate()
    return existed


def reload() -> None:
    """Force a cache rebuild on the next read. Cheap, safe to call from CLIs."""
    _invalidate()


def reset_for_testing() -> None:
    """Wipe every policy row + cache. Only call from the test harness."""
    global _mem_columns, _mem_quotas
    with _lock:
        _mem_columns = {}
        _mem_quotas = {}
        if settings.storage_backend != "memory":
            with db_session() as s:
                s.execute(sa_delete(ColumnPolicyRow))
                s.execute(sa_delete(RoleDailyQuotaRow))
    _invalidate()
