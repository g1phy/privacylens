"""
Deterministic CSV rendering for the two report shapes.

Why a single file with a section-per-table layout instead of separate
CSV files per table:

  * Auditors asked for one artefact per report (easier to archive /
    sign / attach to a ticket). Splitting into N files inflates the
    evidence chain.
  * Each section is preceded by a ``# section:<name>`` comment line so
    downstream tooling can still split on sections if it wants to.

Determinism guarantees:

  * Floats are formatted through :func:`_format_float`, which rounds to
    9 decimal places and strips trailing zeros. This keeps the output
    byte-stable across platforms where ``repr(float)`` differs.
  * Dict-valued fields (mechanism breakdown, severity/type counters)
    are emitted in sorted-key order, not insertion order.
  * Timestamps are always rendered in UTC, ISO-8601 with a trailing
    ``Z``. A naive datetime is treated as UTC.
  * Rows are either already in a deterministic order (the aggregator
    sorts by stable keys) or re-sorted here.

Re-rendering the same report object twice produces the same bytes.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Iterable, Optional

from app.core.reporting.aggregator import (
    AuditSummaryReport,
    PrivacyReport,
    ReportMetadata,
)


def _format_float(value: float) -> str:
    """Render a float with 9-digit precision and stripped trailing zeros.

    ``repr(float)`` is byte-unstable across Python versions for some
    values, and ``f"{x:.9f}"`` leaves trailing zeros that make diffs
    noisy. Strip them, but keep one digit after the dot so integers
    still look like floats (``"1.0"`` not ``"1."``).
    """
    if value != value:  # NaN
        return "nan"
    if value == 0.0:
        return "0.0"
    text = f"{value:.9f}".rstrip("0")
    if text.endswith("."):
        text += "0"
    return text


def _format_dt(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_rows(writer: csv.writer, rows: Iterable[list[str]]) -> None:
    for r in rows:
        writer.writerow(r)


def _write_metadata_block(writer: csv.writer, meta: ReportMetadata) -> None:
    writer.writerow(["# section:metadata"])
    writer.writerow(["key", "value"])
    _write_rows(
        writer,
        [
            ["generated_at", _format_dt(meta.generated_at)],
            ["tenant_id", meta.tenant_id],
            ["from", _format_dt(meta.from_dt)],
            ["to", _format_dt(meta.to_dt)],
            ["generated_by_user_id", meta.generated_by_user_id],
            ["generated_by_role", meta.generated_by_role],
            ["accountant_mode", meta.accountant_mode],
            ["row_cap", str(meta.row_cap)],
            ["truncated", "true" if meta.truncated else "false"],
        ],
    )
    writer.writerow([])


def render_privacy_report_csv(report: PrivacyReport) -> bytes:
    """Render a :class:`PrivacyReport` as deterministic CSV bytes.

    Sections in order:
      1. metadata
      2. scope
      3. summary counters
      4. dataset_usage
      5. mechanism_breakdown
      6. attack_flag_breakdown
      7. recent_queries
    """
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")

    _write_metadata_block(w, report.metadata)

    w.writerow(["# section:scope"])
    w.writerow(["key", "value"])
    w.writerow(["user_id", report.scope.user_id or ""])
    w.writerow(["dataset_id", report.scope.dataset_id or ""])
    w.writerow([])

    w.writerow(["# section:summary"])
    w.writerow(["key", "value"])
    _write_rows(
        w,
        [
            ["total_queries", str(report.total_queries)],
            ["completed_queries", str(report.completed_queries)],
            ["failed_queries", str(report.failed_queries)],
            ["rejected_queries", str(report.rejected_queries)],
            ["policy_rejections", str(report.policy_rejections)],
            ["epsilon_spent_total", _format_float(report.epsilon_spent_total)],
            ["suppressed_rows_total", str(report.suppressed_rows_total)],
        ],
    )
    w.writerow([])

    w.writerow(["# section:dataset_usage"])
    w.writerow(
        [
            "dataset_id",
            "query_count",
            "epsilon_spent_in_window",
            "epsilon_total",
            "epsilon_consumed_lifetime",
            "epsilon_remaining",
            "suppressed_rows",
        ]
    )
    for row in report.dataset_usage:
        w.writerow(
            [
                row.dataset_id,
                str(row.query_count),
                _format_float(row.epsilon_spent_in_window),
                _format_float(row.epsilon_total) if row.epsilon_total is not None else "",
                _format_float(row.epsilon_consumed_lifetime)
                if row.epsilon_consumed_lifetime is not None
                else "",
                _format_float(row.epsilon_remaining)
                if row.epsilon_remaining is not None
                else "",
                str(row.suppressed_rows),
            ]
        )
    w.writerow([])

    w.writerow(["# section:mechanism_breakdown"])
    w.writerow(["mechanism", "query_count"])
    for mechanism in sorted(report.mechanism_breakdown):
        w.writerow([mechanism, str(report.mechanism_breakdown[mechanism])])
    w.writerow([])

    w.writerow(["# section:attack_flag_breakdown"])
    w.writerow(["flag_type", "severity", "count"])
    # aggregator already sorts these; re-sort defensively so the CSV is
    # stable even if the aggregator ever changes its ordering policy.
    for row in sorted(
        report.attack_flag_breakdown,
        key=lambda r: (-r.count, r.flag_type, r.severity),
    ):
        w.writerow([row.flag_type, row.severity, str(row.count)])
    w.writerow([])

    w.writerow(["# section:recent_queries"])
    w.writerow(
        [
            "timestamp",
            "event_type",
            "query_id",
            "dataset_id",
            "epsilon_spent",
            "query_fingerprint",
            "attack_flag_count",
        ]
    )
    for e in report.recent_queries:
        w.writerow(
            [
                e.timestamp,
                e.event_type,
                e.query_id,
                e.dataset_id,
                _format_float(float(e.epsilon_spent)),
                e.query_fingerprint,
                str(len(e.attack_flags)),
            ]
        )

    return buf.getvalue().encode("utf-8")


def render_audit_summary_csv(report: AuditSummaryReport) -> bytes:
    """Render an :class:`AuditSummaryReport` as deterministic CSV bytes.

    Sections in order:
      1. metadata
      2. summary counters
      3. daily_buckets (UTC day)
      4. top_datasets
      5. top_users
      6. attack_flag_counts_by_severity
      7. attack_flag_counts_by_type
    """
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")

    _write_metadata_block(w, report.metadata)

    w.writerow(["# section:summary"])
    w.writerow(["key", "value"])
    _write_rows(
        w,
        [
            ["total_queries", str(report.total_queries)],
            ["completed_queries", str(report.completed_queries)],
            ["failed_queries", str(report.failed_queries)],
            ["rejected_queries", str(report.rejected_queries)],
            ["policy_rejections", str(report.policy_rejections)],
        ],
    )
    w.writerow([])

    w.writerow(["# section:daily_buckets"])
    w.writerow(["day", "query_count", "epsilon_spent"])
    for b in report.daily_buckets:
        w.writerow(
            [b.day.isoformat(), str(b.query_count), _format_float(b.epsilon_spent)]
        )
    w.writerow([])

    w.writerow(["# section:top_datasets"])
    w.writerow(["dataset_id", "query_count", "epsilon_spent"])
    for d in report.top_datasets:
        w.writerow(
            [d.dataset_id, str(d.query_count), _format_float(d.epsilon_spent)]
        )
    w.writerow([])

    w.writerow(["# section:top_users"])
    w.writerow(["user_id", "epsilon_spent", "query_count"])
    for u in report.top_users:
        w.writerow(
            [u.user_id, _format_float(u.epsilon_spent), str(u.query_count)]
        )
    w.writerow([])

    w.writerow(["# section:attack_flag_counts_by_severity"])
    w.writerow(["severity", "count"])
    for severity in sorted(report.attack_flag_counts_by_severity):
        w.writerow(
            [severity, str(report.attack_flag_counts_by_severity[severity])]
        )
    w.writerow([])

    w.writerow(["# section:attack_flag_counts_by_type"])
    w.writerow(["type", "count"])
    for t in sorted(report.attack_flag_counts_by_type):
        w.writerow([t, str(report.attack_flag_counts_by_type[t])])

    return buf.getvalue().encode("utf-8")
