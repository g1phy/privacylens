"""
DB-backed dataset repository.

Replaces the hardcoded module-level ``DATASETS`` dict. The repository loads
:class:`DatasetConfig` rows from PostgreSQL and keeps a thread-safe
in-process cache so read-heavy call sites (every DP query, every cohort
preview, every lifespan view registration) don't hit the DB on the hot
path. The cache is invalidated on ``upsert`` / ``delete`` / ``reload``.

Selection between DB and memory follows ``settings.storage_backend``:

  * ``db``     — loads from PostgreSQL; on first access, if the ``datasets``
                 table is empty, the hardcoded ``EMPLOYEES_DEMO`` is
                 bootstrapped so existing local setups keep working with a
                 single ``alembic upgrade head`` + backend restart.
  * ``memory`` — tests and lightweight dev runs. State lives in an
                 in-process dict seeded with ``EMPLOYEES_DEMO``. No DB
                 contact is made.

The repository is the single source of truth; :mod:`app.core.dataset_registry`
re-exports a dict-like proxy so existing call sites keep using
``DATASETS.get(x)`` / ``DATASETS.values()`` unchanged.
"""
from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Iterable, Optional

from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update as sa_update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.core.db import db_session
from app.models.db import Dataset as DatasetRow
from app.models.db import DatasetColumn as DatasetColumnRow

if TYPE_CHECKING:
    from app.core.dataset_registry import ColumnConfig, DatasetConfig

logger = logging.getLogger(__name__)

_lock = threading.RLock()
_cache: Optional[dict[str, "DatasetConfig"]] = None
_bootstrapped: bool = False
# Per-dataset archived_at, materialised for the memory backend so tests and
# lightweight dev runs can exercise the soft-delete path without Postgres.
_archived_memory: dict[str, datetime] = {}


# ─── Diff helpers ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ColumnSignature:
    """Stable identity for a column. Two configs match iff every column's
    signature is byte-equal in the same set. Used to decide whether an
    upsert is a "swap the parquet" (safe, no --force) or a "schema change"
    (must be explicit) — see ``compute_column_diff``.
    """

    name: str
    type: str
    configured_min: Optional[float]
    configured_max: Optional[float]
    forbidden: bool

    @classmethod
    def of(cls, col: "ColumnConfig") -> "ColumnSignature":
        return cls(
            name=col.name,
            type=col.type,
            configured_min=col.configured_min,
            configured_max=col.configured_max,
            forbidden=col.forbidden,
        )


def _signatures(cfg: "DatasetConfig") -> dict[str, ColumnSignature]:
    return {c.name: ColumnSignature.of(c) for c in cfg.columns}


def compute_column_diff(
    prev: "DatasetConfig", new: "DatasetConfig"
) -> Optional[str]:
    """Return a human-readable diff if column sets differ, else ``None``.

    "Differ" means: a column was added, removed, or any of {type,
    configured_min, configured_max, forbidden} changed for a column with
    the same name. Description-only changes are not flagged — those are
    safe metadata updates that don't change DP semantics.
    """
    a = _signatures(prev)
    b = _signatures(new)
    if a == b:
        return None
    lines: list[str] = []
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    for name in added:
        s = b[name]
        lines.append(f"  + {name} ({s.type})")
    for name in removed:
        s = a[name]
        lines.append(f"  - {name} ({s.type})")
    for name in sorted(set(a) & set(b)):
        if a[name] != b[name]:
            lines.append(f"  ~ {name}: {a[name]} → {b[name]}")
    return "\n".join(lines) if lines else None


# ─── Conversion helpers ──────────────────────────────────────────────────────


def _row_to_config(
    ds: DatasetRow, cols: list[DatasetColumnRow]
) -> "DatasetConfig":
    from app.core.dataset_registry import ColumnConfig, DatasetConfig

    return DatasetConfig(
        dataset_id=ds.dataset_id,
        display_name=ds.display_name,
        description=ds.description or "",
        parquet_path=ds.parquet_path,
        table_name=ds.table_name,
        row_count_approx=int(ds.row_count_approx or 0),
        epsilon_budget_total=float(ds.epsilon_budget_total),
        min_group_size=int(ds.min_group_size),
        allowed_aggregations=list(ds.allowed_aggregations or []),
        archived_at=ds.archived_at,
        columns=[
            ColumnConfig(
                name=c.name,
                type=c.type,
                configured_min=float(c.configured_min) if c.configured_min is not None else None,
                configured_max=float(c.configured_max) if c.configured_max is not None else None,
                default_sensitivity=(
                    float(c.default_sensitivity)
                    if c.default_sensitivity is not None
                    else None
                ),
                forbidden=bool(c.forbidden),
                description=c.description or "",
                categories=list(c.categories) if c.categories is not None else None,
            )
            for c in sorted(cols, key=lambda x: (x.position, x.name))
        ],
    )


# ─── Loading ─────────────────────────────────────────────────────────────────


def _load_from_db() -> dict[str, "DatasetConfig"]:
    with db_session() as session:
        ds_rows = session.execute(select(DatasetRow)).scalars().all()
        col_rows = session.execute(select(DatasetColumnRow)).scalars().all()
    cols_by_ds: dict[str, list[DatasetColumnRow]] = {}
    for c in col_rows:
        cols_by_ds.setdefault(c.dataset_id, []).append(c)
    return {
        ds.dataset_id: _row_to_config(ds, cols_by_ds.get(ds.dataset_id, []))
        for ds in ds_rows
    }


def _memory_seed() -> dict[str, "DatasetConfig"]:
    from app.core.dataset_registry import EMPLOYEES_DEMO

    return {EMPLOYEES_DEMO.dataset_id: EMPLOYEES_DEMO}


def _bootstrap_demo_if_empty() -> None:
    """Seed EMPLOYEES_DEMO into Postgres on first read when the table is empty.

    Keeps existing local + CI setups working after the 0003 migration without
    forcing anyone to run the registration script by hand. Idempotent: after
    the first call the flag is set and a second call is a no-op.
    """
    global _bootstrapped
    if _bootstrapped:
        return
    from app.core.dataset_registry import EMPLOYEES_DEMO

    with db_session() as session:
        existing = session.execute(select(DatasetRow.dataset_id)).scalars().first()
        if existing is not None:
            _bootstrapped = True
            return
    logger.info(
        "datasets table is empty; bootstrapping '%s' from the in-code default",
        EMPLOYEES_DEMO.dataset_id,
    )
    _persist_to_db(EMPLOYEES_DEMO)
    _bootstrapped = True


# ─── Public API ──────────────────────────────────────────────────────────────


def reload() -> dict[str, "DatasetConfig"]:
    """Drop the cache and reload from the active backend."""
    global _cache, _bootstrapped
    with _lock:
        _cache = None
        _bootstrapped = False
    return all()


def all() -> dict[str, "DatasetConfig"]:
    """Return every registered dataset, keyed by ``dataset_id``."""
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        if settings.storage_backend == "memory":
            _cache = _memory_seed()
            return _cache
        _bootstrap_demo_if_empty()
        _cache = _load_from_db()
        return _cache


def get(dataset_id: str) -> Optional["DatasetConfig"]:
    return all().get(dataset_id)


def exists(dataset_id: str) -> bool:
    return dataset_id in all()


def upsert(cfg: "DatasetConfig") -> None:
    """Persist ``cfg`` (insert or full replace) and invalidate the cache.

    This is the low-level data-write primitive used by the bootstrap path
    and the higher-level :func:`register` / :func:`archive` helpers. It
    does **not** emit audit events — callers that need an audit trail
    must go through :func:`register` / :func:`archive`.
    """
    if settings.storage_backend == "memory":
        with _lock:
            cache = all()
            cache[cfg.dataset_id] = cfg
            # Re-registering an archived dataset clears archived_at — the
            # admin's intent is "this is live again". Mirrors the DB path.
            _archived_memory.pop(cfg.dataset_id, None)
        return
    _persist_to_db(cfg)
    with _lock:
        global _cache
        _cache = None  # next read re-fetches


# ─── Audit emission ──────────────────────────────────────────────────────────


def _emit_dataset_audit(
    *,
    event_type: str,
    cfg: "DatasetConfig",
    actor_tenant_id: str,
    actor_user_id: str,
    extra: Optional[dict] = None,
) -> None:
    """Write a non-query audit event for a dataset admin operation.

    Piggy-backs on ``audit_store.record_query`` so dataset operations
    surface in the same ``/v1/audit`` stream as query events. Auditors
    can answer "when did this column appear / change?" with one query.

    Audit emission is best-effort: a failure here is logged but does
    not fail the operation. The dataset has already been persisted by
    the time this is called; surfacing an audit error to the caller
    would be confusing and the persisted state is the source of truth.
    """
    try:
        from app.core import audit_store
        from app.models.schemas import AttackFlag  # noqa: F401 (typing only)

        # Synthetic query_id ties this audit row back to the operation.
        query_id = f"dataset:{cfg.dataset_id}:{uuid.uuid4().hex[:8]}"
        # Fingerprint over the column-set signatures gives auditors a
        # stable ID to compare across registrations of the same dataset.
        sig_str = "|".join(
            f"{n}:{s.type}:{s.configured_min}:{s.configured_max}:{s.forbidden}"
            for n, s in sorted(_signatures(cfg).items())
        )
        fingerprint = sig_str or "<no-columns>"
        flags: list = []
        audit_store.record_query(
            query_id=query_id,
            dataset_id=cfg.dataset_id,
            epsilon_spent=0.0,
            query_fingerprint=fingerprint,
            attack_flags=flags,
            event_type=event_type,
            tenant_id=actor_tenant_id,
            user_id=actor_user_id,
        )
    except Exception as exc:  # pragma: no cover — defensive
        logger.warning(
            "dataset audit emission failed (%s on %s): %s",
            event_type,
            cfg.dataset_id,
            exc,
        )


# ─── High-level operations (audit-emitting) ─────────────────────────────────


@dataclass
class RegistrationOutcome:
    """Result of :func:`register`. Surfaces what audit event was emitted
    and whether a column-set diff was found, so the CLI can render a
    receipt without re-doing the comparison.
    """

    event_type: str  # "dataset_registered" or "dataset_replaced"
    column_diff: Optional[str]
    was_archived: bool  # True if the upsert un-archived an existing row


class DatasetSchemaConflictError(Exception):
    """Raised by :func:`register` when an existing dataset's column set
    differs and ``force=False``. The CLI catches this and instructs the
    operator to re-run with ``--force`` after reviewing the printed diff.
    """

    def __init__(self, dataset_id: str, diff: str) -> None:
        super().__init__(
            f"dataset '{dataset_id}' already exists with a different column set:\n"
            f"{diff}\n\nRe-run with --force to overwrite."
        )
        self.dataset_id = dataset_id
        self.diff = diff


def register(
    cfg: "DatasetConfig",
    *,
    force: bool = False,
    actor_tenant_id: str = "system",
    actor_user_id: str = "register_dataset_cli",
) -> RegistrationOutcome:
    """Register or update a dataset, refusing silent column-set changes.

    Emits ``dataset_registered`` for a brand-new ``dataset_id``,
    ``dataset_replaced`` when an existing dataset's column set differs
    and the caller passed ``force=True``. A column-set change without
    ``force`` raises :class:`DatasetSchemaConflictError` and writes
    nothing — preserving the invariant that "the meaning of a column
    never changes without an audit-bearing decision".

    Re-registering an archived dataset clears ``archived_at``; the audit
    event in that case is ``dataset_registered`` (semantically the
    dataset is new again).
    """
    existing = get(cfg.dataset_id)
    diff: Optional[str] = None
    was_archived = existing is not None and existing.archived_at is not None

    if existing is not None:
        diff = compute_column_diff(existing, cfg)
        if diff is not None and not force:
            raise DatasetSchemaConflictError(cfg.dataset_id, diff)

    upsert(cfg)

    event_type = (
        "dataset_replaced"
        if existing is not None and diff is not None
        else "dataset_registered"
    )
    _emit_dataset_audit(
        event_type=event_type,
        cfg=cfg,
        actor_tenant_id=actor_tenant_id,
        actor_user_id=actor_user_id,
    )
    return RegistrationOutcome(
        event_type=event_type, column_diff=diff, was_archived=was_archived
    )


def archive(
    dataset_id: str,
    *,
    actor_tenant_id: str = "system",
    actor_user_id: str = "register_dataset_cli",
) -> bool:
    """Mark a dataset archived. Returns ``True`` if the row existed and
    was not already archived, ``False`` otherwise.

    Soft-delete only: the row is preserved so historical audit entries
    that reference the dataset still resolve. The API list/schema
    endpoints filter archived rows out. Re-register to restore.
    """
    existing = get(dataset_id)
    if existing is None or existing.archived_at is not None:
        return False

    now = datetime.now(timezone.utc)
    if settings.storage_backend == "memory":
        with _lock:
            cache = all()
            current = cache.get(dataset_id)
            if current is None:
                return False
            from dataclasses import replace as dc_replace

            cache[dataset_id] = dc_replace(current, archived_at=now)
            _archived_memory[dataset_id] = now
    else:
        with db_session() as session:
            result = session.execute(
                sa_update(DatasetRow)
                .where(DatasetRow.dataset_id == dataset_id)
                .values(archived_at=now)
            )
            if (result.rowcount or 0) == 0:
                return False
        with _lock:
            global _cache
            _cache = None

    _emit_dataset_audit(
        event_type="dataset_archived",
        cfg=existing,
        actor_tenant_id=actor_tenant_id,
        actor_user_id=actor_user_id,
        extra={"archived_at": now.isoformat()},
    )
    return True


def delete(dataset_id: str) -> bool:
    """Remove a dataset. Returns True if it existed, False otherwise."""
    if settings.storage_backend == "memory":
        with _lock:
            cache = all()
            return cache.pop(dataset_id, None) is not None
    with db_session() as session:
        result = session.execute(
            sa_delete(DatasetRow).where(DatasetRow.dataset_id == dataset_id)
        )
        existed = (result.rowcount or 0) > 0
    with _lock:
        global _cache
        _cache = None
    return existed


def reset_for_testing() -> None:
    """Drop the in-process cache so the next read rebuilds it."""
    global _cache, _bootstrapped
    with _lock:
        _cache = None
        _bootstrapped = False
        _archived_memory.clear()


# ─── Persistence helpers ─────────────────────────────────────────────────────


def _persist_to_db(cfg: "DatasetConfig") -> None:
    """Upsert a dataset and replace its column set atomically.

    Re-registering an archived dataset clears ``archived_at`` — the
    admin's intent when re-running the CLI is "this is live again".
    """
    with db_session() as session:
        ds_values = {
            "dataset_id": cfg.dataset_id,
            "display_name": cfg.display_name,
            "description": cfg.description or "",
            "parquet_path": cfg.parquet_path,
            "table_name": cfg.table_name,
            "row_count_approx": int(cfg.row_count_approx or 0),
            "epsilon_budget_total": float(cfg.epsilon_budget_total),
            "min_group_size": int(cfg.min_group_size),
            "allowed_aggregations": list(cfg.allowed_aggregations or []),
        }
        stmt = pg_insert(DatasetRow).values(**ds_values)
        update_set = {
            k: stmt.excluded[k]
            for k in ds_values
            if k != "dataset_id"
        }
        # Clear archived_at on overwrite — re-register == un-archive.
        update_set["archived_at"] = None
        stmt = stmt.on_conflict_do_update(
            index_elements=[DatasetRow.dataset_id],
            set_=update_set,
        )
        session.execute(stmt)

        # Replace the column set wholesale — simpler and safer than diffing.
        session.execute(
            sa_delete(DatasetColumnRow).where(
                DatasetColumnRow.dataset_id == cfg.dataset_id
            )
        )
        for idx, col in enumerate(cfg.columns):
            session.add(
                DatasetColumnRow(
                    dataset_id=cfg.dataset_id,
                    name=col.name,
                    type=col.type,
                    configured_min=col.configured_min,
                    configured_max=col.configured_max,
                    default_sensitivity=col.default_sensitivity,
                    forbidden=col.forbidden,
                    description=col.description or "",
                    categories=col.categories,
                    position=idx,
                )
            )
