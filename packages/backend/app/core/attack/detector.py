"""
Attack detector v2 (Phase 3g).

Upgrade of the Phase 3b token-Jaccard detector. Layout:

  * Predicate normalization → ``app.core.attack.normalizer``. Takes the
    raw SQL text and returns a structural canonical form.
  * Thresholds → ``app.core.attack.detector_config``. Per-dataset rows
    override the code defaults.
  * Windowed state → Redis ZSET (primary) / in-process deque
    (fallback). A per-user window and a per-dataset (cross-user)
    window are maintained independently.

Detections performed per call to :func:`check_and_record`:

  1. **Differencing** — current query has a WHERE while some prior
     query on the same dataset didn't (or vice versa). Matches Phase
     3b behaviour; severity ``warning``.

  2. **Averaging / probing cluster** — normalize the current WHERE,
     compute :class:`SimilarityReport` against each prior same-user
     predicate in the window. Flags fire at
     ``score >= config.similarity_threshold``. The cluster size
     (number of historical matches at or above threshold) dictates
     severity + type:

       * 1 match   → ``averaging`` / ``info``
       * adj≥N     → ``probing`` / ``warning``   (N = ``probing_adjacency_threshold``)
       * cluster≥M → ``probing`` / ``critical``  (M = ``critical_escalation_threshold``)

  3. **Cross-user correlation** — when
     ``config.cross_user_enabled`` is true, additionally scan the
     dataset-scoped window (other users' recent queries) and flag
     ``cross_user_correlation`` / ``config.cross_user_severity`` when
     at least one other-user query scores ≥ threshold. Advisory: this
     flag never blocks.

All flags carry Phase 3g metadata: the canonical predicate form, the
similarity score, the cluster size, the cross-user signal, and a
``reason_code`` — enough for an operator to rebuild the decision from
the audit log alone.

Safe degradation:
  * Redis failure → log once per call and fall through to the local
    deque. Correct, just per-replica.
  * Normalizer failure on a malformed WHERE → caught, flag emission is
    skipped for averaging/probing; differencing still fires because
    that check looks at ``has_where`` only.
  * Detector config DB read failure → repo returns the code defaults
    and the detector proceeds.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Optional

from app.config import settings
from app.core import metrics as app_metrics
from app.core import redis_client
from app.core.attack import detector_config
from app.core.attack.normalizer import (
    NormalizedPredicate,
    SimilarityReport,
    normalize_sql,
    similarity,
)
from app.models.schemas import AttackFlag

logger = logging.getLogger(__name__)

_KEY_PREFIX_USER = f"{redis_client.KEY_PREFIX}attack:u:"
_KEY_PREFIX_DATASET = f"{redis_client.KEY_PREFIX}attack:d:"

_LOCAL_LOCK = asyncio.Lock()
# (tenant:user:dataset) → deque[_QueryRecord]  — per-user window
_RECENT_LOCAL_USER: dict[str, deque] = {}  # type: ignore[type-arg]
# (tenant:dataset) → deque[_QueryRecord]  — per-dataset window for cross-user
_RECENT_LOCAL_DATASET: dict[str, deque] = {}  # type: ignore[type-arg]


@dataclass
class _QueryRecord:
    """One stored historical query.

    The ``atoms`` field stores a JSON-encoded list of ``(kind, column,
    op, values)`` tuples — a lossless roundtrip of
    :class:`NormalizedPredicate`. ``has_where`` is duplicated here so
    the differencing check can look at a record without deserializing
    its atoms.
    """

    query_id: str
    user_id: str
    atoms: list[list]  # encoded atoms — see _encode_predicate
    has_where: bool
    sql_fingerprint: str
    canonical_predicate: str

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "_QueryRecord":
        data = json.loads(raw)
        return cls(
            query_id=data["query_id"],
            user_id=data.get("user_id", ""),
            atoms=list(data.get("atoms", [])),
            has_where=bool(data.get("has_where", False)),
            sql_fingerprint=data["sql_fingerprint"],
            canonical_predicate=data.get("canonical_predicate", ""),
        )


# ─── (de)serialization ──────────────────────────────────────────────────────


def _encode_predicate(pred: NormalizedPredicate) -> list[list]:
    return [
        [a.kind, a.column, a.op, list(a.values)] for a in pred.atoms
    ]


def _decode_predicate(
    encoded: list[list], has_where: bool, raw_where: str = "",
) -> NormalizedPredicate:
    from app.core.attack.normalizer import PredicateAtom

    atoms = tuple(
        PredicateAtom(
            kind=str(entry[0]),
            column=str(entry[1]),
            op=str(entry[2]),
            values=tuple(str(v) for v in entry[3]),
        )
        for entry in encoded
    )
    return NormalizedPredicate(
        atoms=atoms, has_where=has_where, raw_where=raw_where,
    )


# ─── Key helpers ────────────────────────────────────────────────────────────


def _user_entry_key(tenant_id: str, user_id: str, dataset_id: str) -> str:
    return f"{tenant_id}:{user_id}:{dataset_id}"


def _dataset_entry_key(tenant_id: str, dataset_id: str) -> str:
    return f"{tenant_id}:{dataset_id}"


def _user_redis_key(tenant_id: str, user_id: str, dataset_id: str) -> str:
    return f"{_KEY_PREFIX_USER}{_user_entry_key(tenant_id, user_id, dataset_id)}"


def _dataset_redis_key(tenant_id: str, dataset_id: str) -> str:
    return f"{_KEY_PREFIX_DATASET}{_dataset_entry_key(tenant_id, dataset_id)}"


# ─── Flag construction ──────────────────────────────────────────────────────


def _severity_for_cluster(
    cluster_size: int,
    probing_threshold: int,
    critical_threshold: int,
) -> tuple[str, str]:
    """Return (type, severity) for a given cluster size.

    Cluster size 1 = a single prior near-duplicate → ``averaging`` /
    ``info``. Past ``probing_threshold`` → ``probing`` / ``warning``.
    Past ``critical_threshold`` → ``probing`` / ``critical``. The type
    escalates from averaging to probing at the same threshold as the
    severity escalates to warning so operators see one narrative shift,
    not two.
    """
    if cluster_size >= critical_threshold:
        return "probing", "critical"
    if cluster_size >= probing_threshold:
        return "probing", "warning"
    return "averaging", "info"


def _reason_code(best_report: SimilarityReport) -> str:
    if best_report.score >= 0.999:
        return "exact_match"
    if best_report.exact_matches > 0 and best_report.adjacent_matches > 0:
        return "partial_overlap"
    if best_report.adjacent_matches > 0:
        return "adjacent_range"
    return "partial_overlap"


def _build_differencing_flag(
    prev: _QueryRecord,
    canonical: str,
) -> AttackFlag:
    return AttackFlag(
        type="differencing",
        severity="warning",
        description=(
            "Potential differencing attack: current query filters a "
            f"subgroup while a recent query on this dataset queried all "
            f"rows (query {prev.query_id[:8]}…). Subtracting aggregates "
            "can reveal individual-level information."
        ),
        related_query_ids=[prev.query_id],
        mitigation_applied="noise_injection",
        normalized_predicate=canonical,
        similarity_score=None,
        cluster_size=None,
        cross_user=prev.user_id != "",
        related_user_ids=None,
        reason_code="no_where_after_where",
    )


def _build_cluster_flag(
    *,
    matched_records: list[_QueryRecord],
    best_report: SimilarityReport,
    config,
    canonical: str,
    cross_user_in_cluster: bool,
    current_user_id: str,
) -> AttackFlag:
    cluster_size = len(matched_records)
    type_, severity = _severity_for_cluster(
        cluster_size,
        config.probing_adjacency_threshold,
        config.critical_escalation_threshold,
    )
    reason = _reason_code(best_report)
    other_user_ids = sorted(
        {r.user_id for r in matched_records if r.user_id and r.user_id != current_user_id}
    )
    if type_ == "probing":
        desc = (
            f"Potential probing pattern: {cluster_size} recent queries on "
            f"this dataset match the current filter structure "
            f"(similarity ≥ {config.similarity_threshold:.2f}). Repeated "
            "slice-and-compare across adjacent subsets is a known "
            "differential-privacy attack; the DP accountant still bounds "
            "the worst-case leakage."
        )
    else:
        desc = (
            f"Potential averaging attack: {best_report.score:.0%} predicate "
            f"similarity with recent query "
            f"{matched_records[0].query_id[:8]}…. Averaging near-identical "
            "noisy results reduces effective noise; the DP accountant "
            "still composes their ε budgets."
        )
    return AttackFlag(
        type=type_,
        severity=severity,
        description=desc,
        related_query_ids=[r.query_id for r in matched_records],
        mitigation_applied="noise_injection",
        normalized_predicate=canonical,
        similarity_score=round(best_report.score, 4),
        cluster_size=cluster_size,
        cross_user=cross_user_in_cluster,
        related_user_ids=other_user_ids or None,
        reason_code=reason,
    )


def _build_cross_user_flag(
    *,
    matched_records: list[_QueryRecord],
    best_report: SimilarityReport,
    config,
    canonical: str,
    current_user_id: str,
) -> AttackFlag:
    other_user_ids = sorted(
        {r.user_id for r in matched_records if r.user_id and r.user_id != current_user_id}
    )
    users_str = ", ".join(u[:8] + "…" for u in other_user_ids) or "(unknown)"
    desc = (
        f"Cross-user correlation: {len(matched_records)} recent queries "
        f"on this dataset from other user(s) [{users_str}] match the "
        f"current filter structure (similarity ≥ "
        f"{config.similarity_threshold:.2f}). Coordinated probing "
        "accelerates averaging attacks; review access logs."
    )
    return AttackFlag(
        type="cross_user_correlation",
        severity=config.cross_user_severity,  # type: ignore[arg-type]
        description=desc,
        related_query_ids=[r.query_id for r in matched_records],
        mitigation_applied="advisory",
        normalized_predicate=canonical,
        similarity_score=round(best_report.score, 4),
        cluster_size=len(matched_records),
        cross_user=True,
        related_user_ids=other_user_ids or None,
        reason_code="cross_user_similarity",
    )


# ─── Core evaluation ────────────────────────────────────────────────────────


def _evaluate(
    *,
    user_window: list[_QueryRecord],
    dataset_window: list[_QueryRecord],
    pred: NormalizedPredicate,
    sql_fp: str,
    current_user_id: str,
    config,
) -> list[AttackFlag]:
    flags: list[AttackFlag] = []
    canonical = pred.canonical()

    # ── Differencing ────────────────────────────────────────────────
    if pred.has_where:
        for prev in user_window:
            if not prev.has_where:
                flags.append(_build_differencing_flag(prev, canonical))
                break
    else:
        # Current is ungrouped; if any recent subgrouped query exists,
        # the same attack applies in the other direction.
        for prev in user_window:
            if prev.has_where:
                flags.append(_build_differencing_flag(prev, canonical))
                break

    # ── Averaging / probing cluster (same user) ─────────────────────
    if pred.has_where:
        matches: list[tuple[_QueryRecord, SimilarityReport]] = []
        for prev in user_window:
            if prev.sql_fingerprint == sql_fp:
                # identical SQL — skipping keeps behaviour consistent
                # with Phase 3b (repeated identical queries are a cache
                # hit, not a fresh attack signal).
                continue
            if not prev.has_where:
                continue
            prev_pred = _decode_predicate(prev.atoms, prev.has_where)
            report = similarity(pred, prev_pred)
            if report.score >= config.similarity_threshold:
                matches.append((prev, report))
        if matches:
            # Best-matching entry comes first — that's what the
            # description quotes.
            matches.sort(key=lambda pr: pr[1].score, reverse=True)
            best_report = matches[0][1]
            matched_records = [m[0] for m in matches]
            cross_user_in_cluster = any(
                r.user_id and r.user_id != current_user_id
                for r in matched_records
            )
            flags.append(
                _build_cluster_flag(
                    matched_records=matched_records,
                    best_report=best_report,
                    config=config,
                    canonical=canonical,
                    cross_user_in_cluster=cross_user_in_cluster,
                    current_user_id=current_user_id,
                )
            )

    # ── Cross-user correlation ──────────────────────────────────────
    # Unlike the same-user cluster check above, we do NOT skip on
    # identical SQL fingerprint here: two different users running the
    # exact same WHERE is precisely the correlation signal we want to
    # surface. Skipping would silence the strongest cross-user pattern.
    if pred.has_where and config.cross_user_enabled:
        xu_matches: list[tuple[_QueryRecord, SimilarityReport]] = []
        for prev in dataset_window:
            if prev.user_id == current_user_id or not prev.user_id:
                continue
            if not prev.has_where:
                continue
            prev_pred = _decode_predicate(prev.atoms, prev.has_where)
            report = similarity(pred, prev_pred)
            if report.score >= config.similarity_threshold:
                xu_matches.append((prev, report))
        if xu_matches:
            xu_matches.sort(key=lambda pr: pr[1].score, reverse=True)
            flags.append(
                _build_cross_user_flag(
                    matched_records=[m[0] for m in xu_matches],
                    best_report=xu_matches[0][1],
                    config=config,
                    canonical=canonical,
                    current_user_id=current_user_id,
                )
            )

    return flags


# ─── Backend ops ────────────────────────────────────────────────────────────


async def _read_redis_window(
    client, key: str, lookback_seconds: int, lookback_window: int,
) -> list[_QueryRecord]:
    now = time.time()
    await client.zremrangebyscore(key, 0, now - lookback_seconds)
    raw = await client.zrange(key, -lookback_window, -1)
    return [_QueryRecord.from_json(m) for m in raw]


async def _append_redis(
    client, key: str, record: _QueryRecord,
    lookback_seconds: int, lookback_window: int,
) -> None:
    now = time.time()
    await client.zadd(key, {record.to_json(): now})
    await client.zremrangebyrank(key, 0, -(lookback_window + 1))
    await client.expire(key, lookback_seconds * 2)


async def _check_via_redis(
    client,
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    record: _QueryRecord,
    pred: NormalizedPredicate,
    config,
) -> list[AttackFlag]:
    user_key = _user_redis_key(tenant_id, user_id, dataset_id)
    dataset_key = _dataset_redis_key(tenant_id, dataset_id)
    user_window = await _read_redis_window(
        client, user_key, config.lookback_seconds, config.lookback_window,
    )
    dataset_window: list[_QueryRecord] = []
    if config.cross_user_enabled:
        dataset_window = await _read_redis_window(
            client, dataset_key,
            config.lookback_seconds, config.lookback_window,
        )

    flags = _evaluate(
        user_window=user_window,
        dataset_window=dataset_window,
        pred=pred,
        sql_fp=record.sql_fingerprint,
        current_user_id=user_id,
        config=config,
    )

    await _append_redis(
        client, user_key, record, config.lookback_seconds, config.lookback_window,
    )
    # dataset window is maintained unconditionally so flipping
    # ``cross_user_enabled`` from off → on doesn't require waiting for
    # the window to refill.
    await _append_redis(
        client, dataset_key, record, config.lookback_seconds, config.lookback_window,
    )
    return flags


async def _check_via_local(
    *,
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    record: _QueryRecord,
    pred: NormalizedPredicate,
    config,
) -> list[AttackFlag]:
    user_key = _user_entry_key(tenant_id, user_id, dataset_id)
    dataset_key = _dataset_entry_key(tenant_id, dataset_id)
    async with _LOCAL_LOCK:
        user_deque = _RECENT_LOCAL_USER.get(user_key)
        if user_deque is None or user_deque.maxlen != config.lookback_window:
            existing = list(user_deque or [])
            user_deque = deque(existing[-config.lookback_window :], maxlen=config.lookback_window)
            _RECENT_LOCAL_USER[user_key] = user_deque
        ds_deque = _RECENT_LOCAL_DATASET.get(dataset_key)
        if ds_deque is None or ds_deque.maxlen != config.lookback_window:
            existing = list(ds_deque or [])
            ds_deque = deque(
                existing[-config.lookback_window :], maxlen=config.lookback_window,
            )
            _RECENT_LOCAL_DATASET[dataset_key] = ds_deque

        user_window = list(user_deque)
        dataset_window = list(ds_deque) if config.cross_user_enabled else []

        flags = _evaluate(
            user_window=user_window,
            dataset_window=dataset_window,
            pred=pred,
            sql_fp=record.sql_fingerprint,
            current_user_id=user_id,
            config=config,
        )
        user_deque.append(record)
        ds_deque.append(record)
    return flags


# ─── Public entry point ─────────────────────────────────────────────────────


async def check_and_record(
    tenant_id: str,
    user_id: str,
    dataset_id: str,
    query_id: str,
    sql: str,
) -> list[AttackFlag]:
    """Check ``sql`` against recent history, record it, and return flags.

    Signature is unchanged from Phase 3b so the existing API call
    sites (see :func:`app.api.queries._run_attack_and_audit`) keep
    working. New metadata surfaces via the extended
    :class:`AttackFlag` schema — old fields remain in the same order
    with the same meaning.
    """
    config = detector_config.get_config(dataset_id)
    try:
        pred = normalize_sql(sql)
    except Exception as exc:
        # Normalization must not crash the query flow. Log and
        # degrade to "no-structural-info" so differencing still works.
        logger.warning(
            "attack_detector: normalize_sql failed for query %s (%s); "
            "degrading to has_where-only",
            query_id, exc,
        )
        has_where = bool(sql) and "where" in sql.lower()
        pred = NormalizedPredicate(atoms=(), has_where=has_where, raw_where="")

    sql_fp = hashlib.sha256(sql.strip().lower().encode()).hexdigest()[:16]
    canonical = pred.canonical()
    record = _QueryRecord(
        query_id=query_id,
        user_id=user_id,
        atoms=_encode_predicate(pred),
        has_where=pred.has_where,
        sql_fingerprint=sql_fp,
        canonical_predicate=canonical,
    )

    client = redis_client.get_client()
    if client is not None:
        try:
            flags = await _check_via_redis(
                client,
                tenant_id=tenant_id,
                user_id=user_id,
                dataset_id=dataset_id,
                record=record,
                pred=pred,
                config=config,
            )
            _log_and_meter(flags, query_id, dataset_id, user_id, pred, config)
            return flags
        except Exception as exc:
            logger.warning(
                "Attack-detector Redis path failed (%s); using local", exc,
            )

    flags = await _check_via_local(
        tenant_id=tenant_id,
        user_id=user_id,
        dataset_id=dataset_id,
        record=record,
        pred=pred,
        config=config,
    )
    _log_and_meter(flags, query_id, dataset_id, user_id, pred, config)
    return flags


def _log_and_meter(
    flags: list[AttackFlag],
    query_id: str,
    dataset_id: str,
    user_id: str,
    pred: NormalizedPredicate,
    config,
) -> None:
    for flag in flags:
        app_metrics.ATTACK_FLAGS_TOTAL.labels(type=flag.type).inc()
        logger.info(
            "attack_flag: type=%s severity=%s dataset=%s user=%s query=%s "
            "score=%s cluster=%s cross_user=%s reason=%s canonical=%r "
            "similarity_threshold=%s",
            flag.type,
            flag.severity,
            dataset_id,
            user_id,
            query_id,
            flag.similarity_score,
            flag.cluster_size,
            flag.cross_user,
            flag.reason_code,
            flag.normalized_predicate,
            config.similarity_threshold,
        )


def reset_for_testing() -> None:
    """Clear all in-process detector state. Only for use in test fixtures."""
    _RECENT_LOCAL_USER.clear()
    _RECENT_LOCAL_DATASET.clear()
