"""Phase 3h — privacy reporting layer.

Aggregates data from :mod:`app.core.audit_store`, :mod:`app.core.budget.ledger`
and the dataset registry into two deterministic report shapes and renders them
to CSV or PDF.

The reporting layer is strictly read-only: it never writes to the ledger or
the audit log. Every public function is pure given the same stored state, so
re-running a report on the same window produces byte-identical CSV output.

Submodules:
  * :mod:`.aggregator` — the two report dataclasses and the code that
    walks the audit log to build them.
  * :mod:`.csv_formatter` — deterministic CSV rendering.
  * :mod:`.pdf_formatter` — reportlab-backed PDF rendering (lazy import
    so tests that never exercise PDF don't pay the import cost).
"""
from app.core.reporting.aggregator import (
    AuditSummaryReport,
    PrivacyReport,
    ReportMetadata,
    ReportScope,
    ReportTooLargeError,
    build_audit_summary_report,
    build_privacy_report,
)

__all__ = [
    "AuditSummaryReport",
    "PrivacyReport",
    "ReportMetadata",
    "ReportScope",
    "ReportTooLargeError",
    "build_audit_summary_report",
    "build_privacy_report",
]
