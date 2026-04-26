"""
Per-dataset attack-detection tunables (Phase 3g).

Provides a single dataclass (:class:`AttackDetectorConfig`) and a repository
for reading / writing per-dataset overrides. The detector always asks for
``get_config(dataset_id)`` — rows that are not seeded fall back to the
module-level :data:`DEFAULT_CONFIG`, so the detector stays operational even
on a fresh database.

Layering mirrors other Phase 3 repos (governance, dataset_repository):

  * DB backend — reads/writes ``dataset_attack_configs``. Writes
    invalidate the in-process cache.
  * Memory backend — in-process dict. Selected when
    ``settings.storage_backend == "memory"``. Used by tests + dev runs.

Defaults are deliberately conservative — they are what Phase 3g ships
with if an operator never seeds the table:

  * ``similarity_threshold=0.75`` — raised from the Phase 3f-era 0.85
    Jaccard because the new normalized-predicate scoring is both more
    stringent (it rewards structural matches, not bag-of-token
    matches) and able to reward partial overlaps. Empirically 0.75 is
    the value at which the seed probing tests in
    :mod:`tests.test_attack_detector_v2` trigger but unrelated
    queries do not.
  * ``probing_adjacency_threshold=3`` — three queries with the same
    normalized shape in the window means "looks like slice-and-compare".
  * ``critical_escalation_threshold=6`` — six queries is overtly
    abusive, not accidental.
  * ``cross_user_enabled=True`` — advisory, emits a warning when two
    different users submit highly-similar suspicious patterns against
    the same dataset.
  * ``cross_user_severity="warning"`` — safe advisory default. An
    operator can escalate to ``critical`` on a sensitive dataset.

Safe defaults:
  * Unknown ``cross_user_severity`` values from a DB row are clamped
    to ``"warning"`` at read time — a malformed row cannot silently
    degrade severity.
  * Out-of-range thresholds are re-clamped in
    :meth:`AttackDetectorConfig.__post_init__` so bugs in the repo /
    migration cannot crash the detector.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, replace
from typing import Optional

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.core.db import db_session
from app.models.db import DatasetAttackConfig as DatasetAttackConfigRow

logger = logging.getLogger(__name__)

_VALID_SEVERITIES = ("info", "warning", "critical")


@dataclass(frozen=True)
class AttackDetectorConfig:
    """Immutable snapshot of the tunables used for one detection pass."""

    dataset_id: str
    similarity_threshold: float = 0.75
    probing_adjacency_threshold: int = 3
    critical_escalation_threshold: int = 6
    lookback_window: int = 20
    lookback_seconds: int = 3600
    cross_user_enabled: bool = True
    cross_user_severity: str = "warning"

    def __post_init__(self) -> None:
        # Clamp defensively — DB CHECK constraints should have caught
        # out-of-range values, but malformed seed files or a manually
        # edited memory row could still reach the detector otherwise.
        object.__setattr__(
            self,
            "similarity_threshold",
            max(0.0, min(1.0, float(self.similarity_threshold))),
        )
        object.__setattr__(
            self,
            "probing_adjacency_threshold",
            max(1, int(self.probing_adjacency_threshold)),
        )
        crit = max(
            int(self.probing_adjacency_threshold),
            int(self.critical_escalation_threshold),
        )
        object.__setattr__(self, "critical_escalation_threshold", crit)
        object.__setattr__(
            self, "lookback_window", max(1, int(self.lookback_window))
        )
        object.__setattr__(
            self, "lookback_seconds", max(1, int(self.lookback_seconds))
        )
        sev = str(self.cross_user_severity)
        if sev not in _VALID_SEVERITIES:
            logger.warning(
                "attack_config: cross_user_severity=%r is not valid "
                "(must be one of %s); falling back to 'warning'",
                sev, _VALID_SEVERITIES,
            )
            sev = "warning"
        object.__setattr__(self, "cross_user_severity", sev)


DEFAULT_CONFIG = AttackDetectorConfig(dataset_id="__default__")


# ─── Module cache + memory backend ──────────────────────────────────────────


_lock = threading.RLock()
_cache: Optional[dict[str, AttackDetectorConfig]] = None
_mem: dict[str, AttackDetectorConfig] = {}


def _row_to_config(r: DatasetAttackConfigRow) -> AttackDetectorConfig:
    return AttackDetectorConfig(
        dataset_id=r.dataset_id,
        similarity_threshold=float(r.similarity_threshold),
        probing_adjacency_threshold=int(r.probing_adjacency_threshold),
        critical_escalation_threshold=int(r.critical_escalation_threshold),
        lookback_window=int(r.lookback_window),
        lookback_seconds=int(r.lookback_seconds),
        cross_user_enabled=bool(r.cross_user_enabled),
        cross_user_severity=str(r.cross_user_severity),
    )


def _load() -> dict[str, AttackDetectorConfig]:
    if settings.storage_backend == "memory":
        return dict(_mem)
    try:
        with db_session() as s:
            rows = s.execute(select(DatasetAttackConfigRow)).scalars().all()
        return {r.dataset_id: _row_to_config(r) for r in rows}
    except Exception as exc:
        # DB outages must not break the detection path — fall back to
        # defaults. The outage is noisy at session-init time; this log
        # line is for the rare case where we lose the DB mid-session.
        logger.warning(
            "attack_config: DB load failed (%s); using code defaults", exc,
        )
        return {}


def _cached() -> dict[str, AttackDetectorConfig]:
    global _cache
    with _lock:
        if _cache is None:
            _cache = _load()
        return _cache


def _invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


# ─── Public reads ───────────────────────────────────────────────────────────


def get_config(dataset_id: str) -> AttackDetectorConfig:
    """Return the per-dataset config or the code default.

    The returned config always has ``dataset_id`` equal to the caller's
    requested ``dataset_id`` even when it comes from ``DEFAULT_CONFIG``,
    so downstream logs / flag metadata don't accidentally report the
    sentinel ``__default__``.
    """
    existing = _cached().get(dataset_id)
    if existing is not None:
        return existing
    return replace(DEFAULT_CONFIG, dataset_id=dataset_id)


def list_configs() -> list[AttackDetectorConfig]:
    return list(_cached().values())


# ─── Writes ─────────────────────────────────────────────────────────────────


def upsert_config(cfg: AttackDetectorConfig) -> None:
    """Insert or fully replace the config row for ``cfg.dataset_id``.

    All clamping already happened in :meth:`__post_init__`; this call
    persists the clamped snapshot unchanged.
    """
    if cfg.dataset_id == DEFAULT_CONFIG.dataset_id:
        raise ValueError(
            "Refusing to persist the reserved '__default__' dataset_id; "
            "code defaults are compiled in."
        )
    if settings.storage_backend == "memory":
        with _lock:
            _mem[cfg.dataset_id] = cfg
    else:
        with db_session() as s:
            stmt = pg_insert(DatasetAttackConfigRow).values(
                dataset_id=cfg.dataset_id,
                similarity_threshold=cfg.similarity_threshold,
                probing_adjacency_threshold=cfg.probing_adjacency_threshold,
                critical_escalation_threshold=cfg.critical_escalation_threshold,
                lookback_window=cfg.lookback_window,
                lookback_seconds=cfg.lookback_seconds,
                cross_user_enabled=cfg.cross_user_enabled,
                cross_user_severity=cfg.cross_user_severity,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["dataset_id"],
                set_={
                    "similarity_threshold": stmt.excluded.similarity_threshold,
                    "probing_adjacency_threshold": (
                        stmt.excluded.probing_adjacency_threshold
                    ),
                    "critical_escalation_threshold": (
                        stmt.excluded.critical_escalation_threshold
                    ),
                    "lookback_window": stmt.excluded.lookback_window,
                    "lookback_seconds": stmt.excluded.lookback_seconds,
                    "cross_user_enabled": stmt.excluded.cross_user_enabled,
                    "cross_user_severity": stmt.excluded.cross_user_severity,
                },
            )
            s.execute(stmt)
    _invalidate()


def delete_config(dataset_id: str) -> bool:
    """Remove the override for ``dataset_id``. Returns True if it existed."""
    if settings.storage_backend == "memory":
        with _lock:
            existed = _mem.pop(dataset_id, None) is not None
    else:
        with db_session() as s:
            result = s.execute(
                sa_delete(DatasetAttackConfigRow).where(
                    DatasetAttackConfigRow.dataset_id == dataset_id,
                )
            )
            existed = (result.rowcount or 0) > 0
    _invalidate()
    return existed


def reload() -> None:
    _invalidate()


def reset_for_testing() -> None:
    """Wipe every config row + cache. Only call from the test harness."""
    global _mem
    with _lock:
        _mem = {}
        if settings.storage_backend != "memory":
            try:
                with db_session() as s:
                    s.execute(sa_delete(DatasetAttackConfigRow))
            except Exception as exc:
                logger.warning(
                    "attack_config.reset_for_testing: DB wipe failed (%s)",
                    exc,
                )
    _invalidate()


__all__ = [
    "AttackDetectorConfig",
    "DEFAULT_CONFIG",
    "get_config",
    "list_configs",
    "upsert_config",
    "delete_config",
    "reload",
    "reset_for_testing",
]
