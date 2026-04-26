"""
Phase 3h — report aggregation.

Builds two deterministic reports from the audit log + ledger + stored
query result envelopes:

  * :class:`PrivacyReport` — privacy usage summary for a specific user
    (or across all users, if scope.user_id is None). Per-dataset ε
    spend, mechanism breakdown, attack-flag breakdown, suppressed-row
    count, and a bounded list of recent queries.

  * :class:`AuditSummaryReport` — activity view for an operator /
    auditor. Query counts over a time window, top datasets by volume,
    top users by ε consumption, policy-rejection and suspicious-flag
    counts.

Data sourcing rules (no new storage layer):

  * The authoritative source for privacy spend is
    :mod:`app.core.budget.ledger`: the value is reported through the
    RDP-cutover accountant because :func:`ledger.get_snapshot` already
    returns the post-cutover numbers. The per-user current-state
    budget (remaining / total / consumed) is pulled from the ledger.
  * The authoritative source for activity is :mod:`app.core.audit_store`.
    ε-per-query is read from the persisted ``AuditEntry.epsilon_spent``
    field so a report's "queries in window" and "ε spent in window"
    both reflect exactly what the ledger recorded at commit time.
  * Mechanism breakdown is sourced by looking up each query's stored
    ``QueryResultEnvelope`` via :func:`audit_store.get_result` and
    reading ``privacy_accounting.mechanism_used``. Missing envelopes
    (e.g. failed / rejected queries) are counted under
    ``"unknown"`` so the totals still match the query count.
  * Suppressed-row counts are sourced from the same envelope's
    ``result.suppressed_row_count``.
  * Attack flags are read straight off the audit entry (every audit
    write carries the flag list produced at query time).
  * Policy rejections are audit entries with
    ``event_type == "query_policy_rejected"``; budget exhaustions are
    ``"query_rejected"``; failures are ``"query_failed"``.

Large-report protection: when the audit store returns more than
``limit`` rows for the requested window, the aggregator raises
:class:`ReportTooLargeError` with the observed count. The API layer
surfaces it as HTTP 413.
"""
from __future__ import annotations

import logging
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional

from app.core import audit_store
from app.core.budget import ledger
from app.core.dataset_registry import DATASETS
from app.models.schemas import AuditEntry

logger = logging.getLogger(__name__)


# ─── Exceptions ─────────────────────────────────────────────────────────────


class ReportTooLargeError(Exception):
    """Raised when a report window contains more rows than the configured cap.

    The aggregator never silently truncates — a truncated privacy report
    could misreport budget totals and mislead an auditor. Callers should
    narrow the window and try again.
    """

    def __init__(self, *, observed_rows: int, limit: int) -> None:
        super().__init__(
            f"Report window contains at least {observed_rows} entries; "
            f"exceeds configured limit of {limit}. Narrow --from/--to "
            "or filter by dataset / user."
        )
        self.observed_rows = observed_rows
        self.limit = limit


# ─── Report shapes ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ReportMetadata:
    """Header block attached to every generated report.

    ``generated_by`` records the identity requesting the report
    (user_id + role) so the PDF cover page shows who asked for this
    export — useful for audit trails.
    ``accountant_mode`` records the authoritative accountant (e.g.
    ``"rdp"`` post-Phase-3c); this way a CSV archived today remains
    interpretable even after future cutovers.
    """

    generated_at: datetime
    tenant_id: str
    from_dt: Optional[datetime]
    to_dt: Optional[datetime]
    generated_by_user_id: str
    generated_by_role: str
    accountant_mode: str
    row_cap: int
    truncated: bool


@dataclass(frozen=True)
class ReportScope:
    """Identifies which slice of data this report covers."""

    user_id: Optional[str] = None
    dataset_id: Optional[str] = None


@dataclass(frozen=True)
class DatasetUsageRow:
    dataset_id: str
    query_count: int
    epsilon_spent_in_window: float
    # Populated only when a single user's report is requested — dataset
    # budgets are per-(user, dataset) so cross-user "remaining" is not a
    # well-defined quantity.
    epsilon_total: Optional[float] = None
    epsilon_consumed_lifetime: Optional[float] = None
    epsilon_remaining: Optional[float] = None
    suppressed_rows: int = 0


@dataclass(frozen=True)
class AttackFlagBreakdownRow:
    flag_type: str
    severity: str
    count: int


@dataclass(frozen=True)
class PrivacyReport:
    metadata: ReportMetadata
    scope: ReportScope
    total_queries: int
    completed_queries: int
    failed_queries: int
    rejected_queries: int
    policy_rejections: int
    epsilon_spent_total: float
    suppressed_rows_total: int
    dataset_usage: list[DatasetUsageRow]
    mechanism_breakdown: dict[str, int]
    attack_flag_breakdown: list[AttackFlagBreakdownRow]
    recent_queries: list[AuditEntry]


@dataclass(frozen=True)
class DailyBucket:
    day: date
    query_count: int
    epsilon_spent: float


@dataclass(frozen=True)
class TopDatasetRow:
    dataset_id: str
    query_count: int
    epsilon_spent: float


@dataclass(frozen=True)
class TopUserRow:
    user_id: str
    epsilon_spent: float
    query_count: int


@dataclass(frozen=True)
class AuditSummaryReport:
    metadata: ReportMetadata
    total_queries: int
    completed_queries: int
    failed_queries: int
    rejected_queries: int
    policy_rejections: int
    daily_buckets: list[DailyBucket]
    top_datasets: list[TopDatasetRow]
    top_users: list[TopUserRow]
    attack_flag_counts_by_severity: dict[str, int]
    attack_flag_counts_by_type: dict[str, int]


# ─── Helpers ────────────────────────────────────────────────────────────────


def _parse_timestamp(raw: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _lookup_envelope_mechanism(query_id: str) -> tuple[Optional[str], int]:
    """Return ``(mechanism_used, suppressed_row_count)`` or ``(None, 0)``.

    Missing envelopes are expected for failed/rejected queries — we
    count them in the ``"unknown"`` mechanism bucket upstream instead
    of raising.
    """
    envelope = audit_store.get_result(query_id)
    if envelope is None:
        return None, 0
    mechanism = envelope.privacy_accounting.mechanism_used
    suppressed = (
        envelope.result.suppressed_row_count if envelope.result else 0
    )
    return mechanism, int(suppressed)


def _event_buckets(entries: list[tuple[str, AuditEntry]]) -> dict[str, int]:
    buckets: Counter[str] = Counter()
    for _uid, e in entries:
        buckets[e.event_type] += 1
    return dict(buckets)


# ─── Public builders ────────────────────────────────────────────────────────


def build_privacy_report(
    *,
    tenant_id: str,
    scope: ReportScope,
    from_dt: Optional[datetime],
    to_dt: Optional[datetime],
    requested_by_user_id: str,
    requested_by_role: str,
    accountant_mode: str,
    recent_queries_cap: int = 20,
    row_cap: int = 2000,
) -> PrivacyReport:
    """Aggregate a privacy usage report for one tenant window.

    Scoping: if ``scope.user_id`` is set, only that user's queries are
    included and dataset-level budget remaining fields are populated.
    If ``scope.user_id`` is None the report spans every user in the
    tenant and budget-remaining fields are left ``None`` — a
    cross-user "remaining" number doesn't have a well-defined meaning
    under per-user ledgers.
    """
    rows, truncated = audit_store.list_for_report(
        tenant_id=tenant_id,
        user_id=scope.user_id,
        dataset_id=scope.dataset_id,
        from_dt=from_dt,
        to_dt=to_dt,
        limit=row_cap,
    )
    if truncated:
        raise ReportTooLargeError(observed_rows=row_cap + 1, limit=row_cap)

    # Event-type counters
    by_type: Counter[str] = Counter()
    eps_total = 0.0
    per_dataset_queries: Counter[str] = Counter()
    per_dataset_eps: dict[str, float] = defaultdict(float)
    per_dataset_suppressed: Counter[str] = Counter()
    mechanism_breakdown: Counter[str] = Counter()
    flag_breakdown: Counter[tuple[str, str]] = Counter()

    for _uid, entry in rows:
        by_type[entry.event_type] += 1
        eps_total += float(entry.epsilon_spent)
        per_dataset_queries[entry.dataset_id] += 1
        per_dataset_eps[entry.dataset_id] += float(entry.epsilon_spent)
        mechanism, suppressed = _lookup_envelope_mechanism(entry.query_id)
        mechanism_breakdown[mechanism or "unknown"] += 1
        per_dataset_suppressed[entry.dataset_id] += suppressed
        for flag in entry.attack_flags:
            flag_breakdown[(flag.type, flag.severity)] += 1

    # Per-user-snapshot merge — only meaningful when scope.user_id is set.
    dataset_usage: list[DatasetUsageRow] = []
    user_snapshot: Optional[dict] = None
    if scope.user_id:
        try:
            user_snapshot = ledger.get_snapshot(tenant_id, scope.user_id)
        except Exception as exc:
            logger.warning(
                "reports: ledger.get_snapshot failed for (%s, %s) (%s); "
                "remaining-budget fields will be None",
                tenant_id, scope.user_id, exc,
            )
            user_snapshot = None

    ledger_index: dict[str, dict] = {}
    if user_snapshot is not None:
        for d in user_snapshot.get("datasets", []):
            ledger_index[d["dataset_id"]] = d

    # Union of dataset ids seen in the window + ids with non-zero ledger
    # state, so a user who hasn't run a query in the window but has a
    # consumed budget shows up with a zeroed spend row rather than
    # vanishing from the report.
    all_dataset_ids: set[str] = set(per_dataset_queries.keys())
    if user_snapshot is not None:
        for d in user_snapshot.get("datasets", []):
            if float(d.get("consumed", 0.0)) > 0.0 or float(d.get("reserved", 0.0)) > 0.0:
                all_dataset_ids.add(d["dataset_id"])

    for dataset_id in sorted(all_dataset_ids):
        snap = ledger_index.get(dataset_id)
        dataset_usage.append(
            DatasetUsageRow(
                dataset_id=dataset_id,
                query_count=per_dataset_queries.get(dataset_id, 0),
                epsilon_spent_in_window=per_dataset_eps.get(dataset_id, 0.0),
                epsilon_total=(float(snap["total"]) if snap else None),
                epsilon_consumed_lifetime=(
                    float(snap["consumed"]) if snap else None
                ),
                epsilon_remaining=(float(snap["remaining"]) if snap else None),
                suppressed_rows=per_dataset_suppressed.get(dataset_id, 0),
            )
        )

    # Recent queries section — pulled from the same rows, already newest-first.
    recent = [e for (_u, e) in rows[:recent_queries_cap]]

    # Deterministic ordering for the flag breakdown.
    flag_rows = [
        AttackFlagBreakdownRow(flag_type=t, severity=s, count=c)
        for (t, s), c in sorted(
            flag_breakdown.items(), key=lambda kv: (-kv[1], kv[0])
        )
    ]

    metadata = ReportMetadata(
        generated_at=datetime.now(timezone.utc),
        tenant_id=tenant_id,
        from_dt=from_dt,
        to_dt=to_dt,
        generated_by_user_id=requested_by_user_id,
        generated_by_role=requested_by_role,
        accountant_mode=accountant_mode,
        row_cap=row_cap,
        truncated=False,
    )
    return PrivacyReport(
        metadata=metadata,
        scope=scope,
        total_queries=sum(by_type.values()),
        completed_queries=by_type.get("query_completed", 0),
        failed_queries=by_type.get("query_failed", 0),
        rejected_queries=by_type.get("query_rejected", 0),
        policy_rejections=by_type.get("query_policy_rejected", 0),
        epsilon_spent_total=eps_total,
        suppressed_rows_total=sum(per_dataset_suppressed.values()),
        dataset_usage=dataset_usage,
        mechanism_breakdown=dict(mechanism_breakdown),
        attack_flag_breakdown=flag_rows,
        recent_queries=recent,
    )


def build_audit_summary_report(
    *,
    tenant_id: str,
    from_dt: Optional[datetime],
    to_dt: Optional[datetime],
    requested_by_user_id: str,
    requested_by_role: str,
    accountant_mode: str,
    top_n: int = 10,
    row_cap: int = 2000,
) -> AuditSummaryReport:
    """Aggregate an operator-view audit activity summary.

    Always tenant-scoped. No per-user filter — the whole point of this
    report is cross-user activity.
    """
    rows, truncated = audit_store.list_for_report(
        tenant_id=tenant_id,
        user_id=None,
        dataset_id=None,
        from_dt=from_dt,
        to_dt=to_dt,
        limit=row_cap,
    )
    if truncated:
        raise ReportTooLargeError(observed_rows=row_cap + 1, limit=row_cap)

    by_type: Counter[str] = Counter()
    daily: dict[date, dict[str, float]] = defaultdict(
        lambda: {"count": 0, "epsilon": 0.0}
    )
    dataset_counts: Counter[str] = Counter()
    dataset_eps: dict[str, float] = defaultdict(float)
    user_counts: Counter[str] = Counter()
    user_eps: dict[str, float] = defaultdict(float)
    severity_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()

    for user_id, entry in rows:
        by_type[entry.event_type] += 1
        ts = _parse_timestamp(entry.timestamp)
        bucket_day = ts.astimezone(timezone.utc).date() if ts else None
        if bucket_day is not None:
            daily[bucket_day]["count"] += 1
            daily[bucket_day]["epsilon"] += float(entry.epsilon_spent)
        dataset_counts[entry.dataset_id] += 1
        dataset_eps[entry.dataset_id] += float(entry.epsilon_spent)
        user_counts[user_id] += 1
        user_eps[user_id] += float(entry.epsilon_spent)
        for flag in entry.attack_flags:
            severity_counts[flag.severity] += 1
            type_counts[flag.type] += 1

    daily_rows = [
        DailyBucket(day=d, query_count=int(v["count"]), epsilon_spent=v["epsilon"])
        for d, v in sorted(daily.items())
    ]
    top_datasets = [
        TopDatasetRow(
            dataset_id=d,
            query_count=dataset_counts[d],
            epsilon_spent=dataset_eps[d],
        )
        for d, _ in dataset_counts.most_common(top_n)
    ]
    top_users = [
        TopUserRow(
            user_id=u,
            epsilon_spent=user_eps[u],
            query_count=user_counts[u],
        )
        for u, _ in sorted(
            user_eps.items(), key=lambda kv: (-kv[1], kv[0])
        )[:top_n]
    ]

    metadata = ReportMetadata(
        generated_at=datetime.now(timezone.utc),
        tenant_id=tenant_id,
        from_dt=from_dt,
        to_dt=to_dt,
        generated_by_user_id=requested_by_user_id,
        generated_by_role=requested_by_role,
        accountant_mode=accountant_mode,
        row_cap=row_cap,
        truncated=False,
    )
    return AuditSummaryReport(
        metadata=metadata,
        total_queries=sum(by_type.values()),
        completed_queries=by_type.get("query_completed", 0),
        failed_queries=by_type.get("query_failed", 0),
        rejected_queries=by_type.get("query_rejected", 0),
        policy_rejections=by_type.get("query_policy_rejected", 0),
        daily_buckets=daily_rows,
        top_datasets=top_datasets,
        top_users=top_users,
        attack_flag_counts_by_severity=dict(severity_counts),
        attack_flag_counts_by_type=dict(type_counts),
    )


# Referenced DATASETS so linters keep the import — it enables dataset_id
# sanity in future validators and documents the integration surface.
_ = DATASETS
