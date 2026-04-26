"""
GET /v1/reports/privacy — privacy usage report (CSV or PDF).
GET /v1/reports/audit   — audit activity summary (CSV or PDF).

Authorization model (Phase 3h):

  * ADMIN    — may request any user's privacy report; may request the
               audit summary.
  * AUDITOR  — may request any user's privacy report; may request the
               audit summary.
  * ANALYST  — may request their own privacy report only. Explicitly
               cannot request another user's report and cannot request
               the audit summary (cross-user view is privileged).

Anything else → 403. The enforcement lives in :func:`_authorize_privacy_scope`
and :func:`_authorize_audit_summary`; the endpoints are thin wrappers
that parse query params and call the aggregator + the chosen formatter.

Windows / pagination:

  * ``from`` and ``to`` are ISO-8601 timestamps. Naive inputs are
    treated as UTC. Missing bounds are interpreted as "unbounded on
    that side", subject to the row cap.
  * ``dataset_id`` narrows the privacy report to one dataset.
  * The aggregator raises :class:`ReportTooLargeError` when the
    requested window returns more rows than the per-request row cap.
    That surfaces here as HTTP 413 so the caller can shrink the
    window; a silent truncation would mislead an auditor.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response

from app.config import settings
from app.core.rbac import require_roles
from app.core.reporting import (
    ReportScope,
    ReportTooLargeError,
    build_audit_summary_report,
    build_privacy_report,
)
from app.core.reporting.csv_formatter import (
    render_audit_summary_csv,
    render_privacy_report_csv,
)
from app.core.reporting.pdf_formatter import (
    PdfRenderingUnavailableError,
    render_audit_summary_pdf,
    render_privacy_report_pdf,
)
from app.core.roles import ADMIN_ROLES, ROLE_ANALYST, ROLE_AUDITOR
from app.deps import Identity

logger = logging.getLogger(__name__)

router = APIRouter(tags=["reports"])


# Auditor + admin can request any user's privacy report and the audit
# summary. Analysts can request their own privacy report only (enforced
# in the handler body — the dep only asserts they are authenticated).
_REPORT_AUDIENCE = frozenset({*ADMIN_ROLES, ROLE_AUDITOR, ROLE_ANALYST})
_AUDIT_SUMMARY_AUDIENCE = frozenset({*ADMIN_ROLES, ROLE_AUDITOR})


def _parse_iso(raw: Optional[str], *, field_name: str) -> Optional[datetime]:
    if raw is None or raw == "":
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name}: expected ISO-8601, got '{raw}'",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _validate_window(
    from_dt: Optional[datetime], to_dt: Optional[datetime]
) -> None:
    if from_dt is not None and to_dt is not None and from_dt > to_dt:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="'from' must be earlier than or equal to 'to'.",
        )


def _authorize_privacy_scope(identity: Identity, user_id: Optional[str]) -> str:
    """Return the effective user_id for the privacy report, or raise 403.

    Analysts: ``user_id`` must be their own (omitted or matching).
    Admins / auditors: any value, or omitted for a cross-user view.
    """
    if identity.role == ROLE_ANALYST:
        if user_id is not None and user_id != identity.user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Analysts can only request their own privacy report.",
            )
        return identity.user_id
    return user_id or ""  # admin/auditor may pass empty for cross-user


def _filename(prefix: str, fmt: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}-{ts}.{fmt}"


def _media_type(fmt: str) -> str:
    if fmt == "pdf":
        return "application/pdf"
    return "text/csv; charset=utf-8"


def _too_large(exc: ReportTooLargeError) -> HTTPException:
    # Named HTTP_413_CONTENT_TOO_LARGE in newer Starlette; hardcode the
    # numeric status so the import works on both.
    return HTTPException(status_code=413, detail=str(exc))


def _render_pdf_or_503(fn, *args, **kwargs) -> bytes:
    try:
        return fn(*args, **kwargs)
    except PdfRenderingUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.get("/reports/privacy")
async def privacy_report(
    format: Literal["csv", "pdf"] = Query(default="csv", description="Export format"),
    user_id: Optional[str] = Query(
        default=None,
        description=(
            "Target user_id. Analysts may only omit this or pass their own "
            "user_id; admins/auditors may pass any value, or omit for a "
            "cross-user view."
        ),
    ),
    dataset_id: Optional[str] = Query(
        default=None, description="Narrow the report to one dataset."
    ),
    from_: Optional[str] = Query(
        default=None,
        alias="from",
        description="ISO-8601 window start. Naive inputs treated as UTC.",
    ),
    to: Optional[str] = Query(
        default=None, description="ISO-8601 window end."
    ),
    identity: Identity = Depends(require_roles(*_REPORT_AUDIENCE)),
) -> Response:
    """Render a privacy usage report for one user (or all users in tenant)."""
    effective_user_id = _authorize_privacy_scope(identity, user_id) or None
    from_dt = _parse_iso(from_, field_name="from")
    to_dt = _parse_iso(to, field_name="to")
    _validate_window(from_dt, to_dt)

    scope = ReportScope(user_id=effective_user_id, dataset_id=dataset_id or None)
    try:
        report = build_privacy_report(
            tenant_id=identity.tenant_id,
            scope=scope,
            from_dt=from_dt,
            to_dt=to_dt,
            requested_by_user_id=identity.user_id,
            requested_by_role=identity.role,
            accountant_mode=settings.accountant_mode,
            recent_queries_cap=settings.report_recent_queries_cap,
            row_cap=settings.report_row_cap,
        )
    except ReportTooLargeError as exc:
        raise _too_large(exc) from exc

    if format == "pdf":
        payload = _render_pdf_or_503(render_privacy_report_pdf, report)
    else:
        payload = render_privacy_report_csv(report)

    filename = _filename("privacy-report", format)
    return Response(
        content=payload,
        media_type=_media_type(format),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reports/audit")
async def audit_summary_report(
    format: Literal["csv", "pdf"] = Query(default="csv", description="Export format"),
    from_: Optional[str] = Query(default=None, alias="from"),
    to: Optional[str] = Query(default=None),
    identity: Identity = Depends(require_roles(*_AUDIT_SUMMARY_AUDIENCE)),
) -> Response:
    """Render the tenant-wide audit activity summary (admin / auditor only)."""
    from_dt = _parse_iso(from_, field_name="from")
    to_dt = _parse_iso(to, field_name="to")
    _validate_window(from_dt, to_dt)

    try:
        report = build_audit_summary_report(
            tenant_id=identity.tenant_id,
            from_dt=from_dt,
            to_dt=to_dt,
            requested_by_user_id=identity.user_id,
            requested_by_role=identity.role,
            accountant_mode=settings.accountant_mode,
            row_cap=settings.report_row_cap,
        )
    except ReportTooLargeError as exc:
        raise _too_large(exc) from exc

    if format == "pdf":
        payload = _render_pdf_or_503(render_audit_summary_pdf, report)
    else:
        payload = render_audit_summary_csv(report)

    filename = _filename("audit-summary", format)
    return Response(
        content=payload,
        media_type=_media_type(format),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
