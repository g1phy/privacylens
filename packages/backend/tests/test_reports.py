"""
Tests for the Phase 3h reporting layer:

  * Aggregation correctness (:mod:`app.core.reporting.aggregator`).
  * Deterministic CSV rendering.
  * PDF smoke (reportlab available in dev).
  * /v1/reports/* RBAC (admin, auditor, analyst self-only).
  * Window filtering, row-cap 413, invalid-input 400.

Tests run on the in-memory backend (see conftest.py) — no Postgres is
required.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

import pytest
from fastapi.testclient import TestClient

from app.core import audit_store
from app.core.budget import ledger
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
    render_audit_summary_pdf,
    render_privacy_report_pdf,
)
from app.main import app
from app.models.schemas import (
    AttackFlag,
    BudgetScopeDetail,
    BudgetSnapshot,
    ColumnNoiseMetadata,
    DatasetBudget,
    NoiseMetadata,
    PrivacyAccounting,
    QueryMetadata,
    QueryResult,
    QueryResultEnvelope,
)


# ─── Fixtures ───────────────────────────────────────────────────────────────


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as c:
        yield c


def _make_envelope(query_id: str, *, mechanism: str = "laplace", suppressed: int = 0) -> QueryResultEnvelope:
    col = ColumnNoiseMetadata(
        noise_scale=1.0,
        sensitivity=1.0,
        mechanism=mechanism,
        ci_half_width_68=1.0,
        ci_half_width_95=2.0,
        ci_half_width_99=3.0,
        signal_to_noise_ratio=5.0,
        noise_dominates=False,
    )
    return QueryResultEnvelope(
        query_id=query_id,
        status="completed",
        simulated=False,
        cached=False,
        cache_expires_at=None,
        result=QueryResult(
            rows=[],
            total_rows=0,
            suppressed_row_count=suppressed,
            noise_metadata=NoiseMetadata(
                mechanism=mechanism, composition_method="sequential", columns={"count": col}
            ),
        ),
        privacy_accounting=PrivacyAccounting(
            requested_epsilon=0.5,
            effective_epsilon=0.5,
            epsilon_spent=0.5,
            delta_spent=0.0,
            mechanism_used=mechanism,
            composition_method="sequential",
            from_cache=False,
        ),
        budget=BudgetSnapshot(
            **{"global": BudgetScopeDetail(total=10.0, consumed=0.5, remaining=9.5, reserved=0.0)},
            datasets=[DatasetBudget(dataset_id="employees_demo", total=10.0, consumed=0.5, remaining=9.5, reserved=0.0)],
            budget_exhausted=False,
        ),
        attack_flags=[],
        query_metadata=QueryMetadata(
            execution_time_ms=42,
            rows_scanned=1000,
            sensitivity_computed={},
            query_rewritten=False,
            outlier_records_excluded=0,
        ),
        simulation=None,
    )


def _record(
    *,
    query_id: str,
    tenant_id: str = "t1",
    user_id: str = "u-alice",
    dataset_id: str = "employees_demo",
    epsilon: float = 0.5,
    event_type: str = "query_completed",
    attack_flags: Optional[list[AttackFlag]] = None,
) -> None:
    audit_store.record_query(
        query_id=query_id,
        dataset_id=dataset_id,
        epsilon_spent=epsilon,
        query_fingerprint=f"fp-{query_id}",
        attack_flags=attack_flags or [],
        event_type=event_type,
        tenant_id=tenant_id,
        user_id=user_id,
    )


# ─── Aggregator unit tests ──────────────────────────────────────────────────


def test_privacy_report_empty_window() -> None:
    report = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(user_id="u-alice"),
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    assert report.total_queries == 0
    assert report.completed_queries == 0
    assert report.epsilon_spent_total == 0.0
    assert report.recent_queries == []
    assert report.mechanism_breakdown == {}


def test_privacy_report_counts_events_and_epsilon() -> None:
    _record(query_id="q1", epsilon=0.5, event_type="query_completed")
    _record(query_id="q2", epsilon=0.25, event_type="query_completed")
    _record(query_id="q3", epsilon=0.0, event_type="query_failed")
    _record(query_id="q4", epsilon=0.0, event_type="query_rejected")
    _record(query_id="q5", epsilon=0.0, event_type="query_policy_rejected")

    audit_store.store_result(
        "q1", _make_envelope("q1", mechanism="laplace", suppressed=2),
        tenant_id="t1", user_id="u-alice", dataset_id="employees_demo",
    )
    audit_store.store_result(
        "q2", _make_envelope("q2", mechanism="gaussian", suppressed=1),
        tenant_id="t1", user_id="u-alice", dataset_id="employees_demo",
    )

    report = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(user_id="u-alice"),
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    assert report.total_queries == 5
    assert report.completed_queries == 2
    assert report.failed_queries == 1
    assert report.rejected_queries == 1
    assert report.policy_rejections == 1
    assert report.epsilon_spent_total == pytest.approx(0.75)
    assert report.mechanism_breakdown["laplace"] == 1
    assert report.mechanism_breakdown["gaussian"] == 1
    # q3/q4/q5 have no envelope stored — they land in "unknown"
    assert report.mechanism_breakdown["unknown"] == 3
    assert report.suppressed_rows_total == 3  # 2 + 1


def test_privacy_report_attack_flag_breakdown_sorted_by_count() -> None:
    warn = AttackFlag(
        type="differencing",
        severity="warning",
        description="d",
        related_query_ids=[],
        mitigation_applied="noise_injection",
    )
    crit = AttackFlag(
        type="probing",
        severity="critical",
        description="p",
        related_query_ids=[],
        mitigation_applied="rejection",
    )
    _record(query_id="q1", attack_flags=[warn, warn, crit])
    _record(query_id="q2", attack_flags=[warn, crit])

    report = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(user_id="u-alice"),
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    rows = report.attack_flag_breakdown
    # warning/differencing -> 3, critical/probing -> 2 → warning first
    assert rows[0].flag_type == "differencing" and rows[0].severity == "warning"
    assert rows[0].count == 3
    assert rows[1].flag_type == "probing" and rows[1].severity == "critical"
    assert rows[1].count == 2


def test_privacy_report_scope_user_filters_cross_user() -> None:
    _record(query_id="q-alice", user_id="u-alice", epsilon=0.3)
    _record(query_id="q-bob", user_id="u-bob", epsilon=0.7)

    alice = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(user_id="u-alice"),
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    assert alice.total_queries == 1
    assert alice.epsilon_spent_total == pytest.approx(0.3)


def test_privacy_report_cross_user_leaves_remaining_none() -> None:
    _record(query_id="q-alice", user_id="u-alice", epsilon=0.3)
    _record(query_id="q-bob", user_id="u-bob", epsilon=0.7)

    report = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(),  # no user_id
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    assert report.total_queries == 2
    for row in report.dataset_usage:
        assert row.epsilon_remaining is None
        assert row.epsilon_total is None


def test_privacy_report_per_user_scope_merges_ledger_remaining() -> None:
    ledger.reset_for_testing()
    ledger.reserve("t1", "u-alice", "employees_demo", "q-ledger", effective_epsilon=0.5)
    ledger.commit("q-ledger", epsilon_spent=0.5)
    # Record the audit row that matches so the aggregator's dataset_usage
    # shows both in-window and lifetime figures on the same row.
    _record(query_id="q-ledger", user_id="u-alice", epsilon=0.5)

    report = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(user_id="u-alice"),
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="rdp",
    )
    row = next(r for r in report.dataset_usage if r.dataset_id == "employees_demo")
    assert row.epsilon_total is not None and row.epsilon_total > 0
    assert row.epsilon_consumed_lifetime == pytest.approx(0.5)
    assert row.epsilon_remaining is not None


def test_privacy_report_row_cap_raises() -> None:
    for i in range(6):
        _record(query_id=f"q{i}", epsilon=0.1)
    with pytest.raises(ReportTooLargeError):
        build_privacy_report(
            tenant_id="t1",
            scope=ReportScope(user_id="u-alice"),
            from_dt=None,
            to_dt=None,
            requested_by_user_id="u-admin",
            requested_by_role="ADMIN",
            accountant_mode="sequential",
            row_cap=3,
        )


def test_audit_summary_counts_daily_and_top_n() -> None:
    _record(query_id="a1", user_id="u-alice", epsilon=0.2)
    _record(query_id="a2", user_id="u-alice", epsilon=0.5)
    _record(query_id="b1", user_id="u-bob", epsilon=0.7)
    _record(
        query_id="b2",
        user_id="u-bob",
        dataset_id="employees_demo",
        event_type="query_failed",
        epsilon=0.0,
    )

    report = build_audit_summary_report(
        tenant_id="t1",
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
        top_n=5,
    )
    assert report.total_queries == 4
    assert report.completed_queries == 3
    assert report.failed_queries == 1
    assert len(report.daily_buckets) >= 1
    # top_users sorted by ε desc — bob (0.7) > alice (0.7 combined).
    users = {u.user_id: u.epsilon_spent for u in report.top_users}
    assert pytest.approx(users["u-alice"]) == 0.7
    assert pytest.approx(users["u-bob"]) == 0.7


def test_audit_summary_row_cap_raises() -> None:
    for i in range(5):
        _record(query_id=f"q{i}")
    with pytest.raises(ReportTooLargeError):
        build_audit_summary_report(
            tenant_id="t1",
            from_dt=None,
            to_dt=None,
            requested_by_user_id="u-admin",
            requested_by_role="ADMIN",
            accountant_mode="sequential",
            row_cap=2,
        )


# ─── list_for_report() correctness ──────────────────────────────────────────


def test_list_for_report_filters_by_user_and_dataset() -> None:
    _record(query_id="a1", user_id="u-alice", dataset_id="employees_demo")
    _record(query_id="a2", user_id="u-alice", dataset_id="employees_demo")
    _record(query_id="b1", user_id="u-bob", dataset_id="employees_demo")

    rows, truncated = audit_store.list_for_report(
        tenant_id="t1", user_id="u-alice", limit=100
    )
    assert truncated is False
    assert {e.query_id for _u, e in rows} == {"a1", "a2"}

    rows2, _ = audit_store.list_for_report(
        tenant_id="t1",
        dataset_id="employees_demo",
        limit=100,
    )
    assert len(rows2) == 3


def test_list_for_report_window_filters() -> None:
    _record(query_id="q1")
    now = datetime.now(timezone.utc)
    # Far-future lower bound → nothing should match.
    rows, _ = audit_store.list_for_report(
        tenant_id="t1",
        user_id="u-alice",
        from_dt=now + timedelta(days=365),
        limit=100,
    )
    assert rows == []
    # Far-past lower bound → matches.
    rows, _ = audit_store.list_for_report(
        tenant_id="t1",
        user_id="u-alice",
        from_dt=now - timedelta(days=365),
        limit=100,
    )
    assert len(rows) == 1


def test_list_for_report_truncated_flag_set() -> None:
    for i in range(5):
        _record(query_id=f"q{i}")
    rows, truncated = audit_store.list_for_report(
        tenant_id="t1", user_id="u-alice", limit=3
    )
    assert len(rows) == 3
    assert truncated is True


# ─── CSV determinism ────────────────────────────────────────────────────────


def test_privacy_csv_deterministic() -> None:
    _record(query_id="q1", epsilon=0.5)
    _record(query_id="q2", epsilon=0.25)
    audit_store.store_result(
        "q1", _make_envelope("q1", mechanism="laplace"),
        tenant_id="t1", user_id="u-alice", dataset_id="employees_demo",
    )

    report = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(user_id="u-alice"),
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    csv1 = render_privacy_report_csv(report)
    csv2 = render_privacy_report_csv(report)
    assert csv1 == csv2
    assert b"# section:metadata" in csv1
    assert b"# section:dataset_usage" in csv1
    assert b"# section:mechanism_breakdown" in csv1
    assert b"# section:recent_queries" in csv1


def test_audit_summary_csv_deterministic_and_sections_present() -> None:
    _record(query_id="q1", epsilon=0.5, user_id="u-alice")
    _record(query_id="q2", epsilon=0.25, user_id="u-bob")

    report = build_audit_summary_report(
        tenant_id="t1",
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    csv1 = render_audit_summary_csv(report)
    csv2 = render_audit_summary_csv(report)
    assert csv1 == csv2
    assert b"# section:daily_buckets" in csv1
    assert b"# section:top_datasets" in csv1
    assert b"# section:top_users" in csv1


# ─── PDF smoke (reportlab is a hard dep in 3h) ──────────────────────────────


def test_privacy_pdf_smoke() -> None:
    _record(query_id="q1")
    report = build_privacy_report(
        tenant_id="t1",
        scope=ReportScope(user_id="u-alice"),
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    payload = render_privacy_report_pdf(report)
    assert payload.startswith(b"%PDF-")
    assert len(payload) > 400


def test_audit_summary_pdf_smoke() -> None:
    _record(query_id="q1")
    report = build_audit_summary_report(
        tenant_id="t1",
        from_dt=None,
        to_dt=None,
        requested_by_user_id="u-admin",
        requested_by_role="ADMIN",
        accountant_mode="sequential",
    )
    payload = render_audit_summary_pdf(report)
    assert payload.startswith(b"%PDF-")
    assert len(payload) > 400


# ─── /v1/reports/* HTTP surface ─────────────────────────────────────────────


def _h(role: str, user: str = "u-alice", tenant: str = "t1") -> dict[str, str]:
    return {"X-Role": role, "X-User-Id": user, "X-Tenant-Id": tenant}


def test_privacy_report_endpoint_csv_for_analyst_self(client) -> None:
    _record(query_id="q1", tenant_id="t1", user_id="u-alice", epsilon=0.5)
    resp = client.get("/v1/reports/privacy?format=csv", headers=_h("ANALYST"))
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert b"# section:summary" in resp.content


def test_privacy_report_analyst_cannot_request_other_user(client) -> None:
    resp = client.get(
        "/v1/reports/privacy?user_id=u-bob",
        headers=_h("ANALYST", user="u-alice"),
    )
    assert resp.status_code == 403


def test_privacy_report_admin_can_request_any_user(client) -> None:
    _record(query_id="q-bob", tenant_id="t1", user_id="u-bob", epsilon=0.5)
    resp = client.get(
        "/v1/reports/privacy?user_id=u-bob",
        headers=_h("ADMIN", user="u-admin"),
    )
    assert resp.status_code == 200
    # The returned CSV must identify the scoped user so the auditor can
    # see they got the right one.
    assert b"u-bob" in resp.content


def test_privacy_report_auditor_cross_user_view(client) -> None:
    _record(query_id="q-a", tenant_id="t1", user_id="u-alice")
    _record(query_id="q-b", tenant_id="t1", user_id="u-bob")
    resp = client.get(
        "/v1/reports/privacy",  # no user_id → cross-user
        headers=_h("AUDITOR", user="u-auditor"),
    )
    assert resp.status_code == 200


def test_privacy_report_pdf_smoke(client) -> None:
    _record(query_id="q1", tenant_id="t1", user_id="u-alice")
    resp = client.get(
        "/v1/reports/privacy?format=pdf",
        headers=_h("ANALYST"),
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content.startswith(b"%PDF-")
    assert "attachment" in resp.headers["content-disposition"]


def test_audit_summary_endpoint_blocks_analyst(client) -> None:
    resp = client.get("/v1/reports/audit", headers=_h("ANALYST"))
    assert resp.status_code == 403


def test_audit_summary_endpoint_allows_auditor(client) -> None:
    _record(query_id="q1", tenant_id="t1", user_id="u-alice")
    resp = client.get("/v1/reports/audit", headers=_h("AUDITOR", user="u-auditor"))
    assert resp.status_code == 200
    assert b"# section:daily_buckets" in resp.content


def test_audit_summary_endpoint_allows_admin(client) -> None:
    resp = client.get("/v1/reports/audit", headers=_h("ADMIN", user="u-admin"))
    assert resp.status_code == 200


def test_report_invalid_window_returns_400(client) -> None:
    resp = client.get(
        "/v1/reports/privacy?from=not-a-date",
        headers=_h("ANALYST"),
    )
    assert resp.status_code == 400


def test_report_window_from_after_to_returns_400(client) -> None:
    resp = client.get(
        "/v1/reports/privacy?from=2030-01-02T00:00:00Z&to=2030-01-01T00:00:00Z",
        headers=_h("ANALYST"),
    )
    assert resp.status_code == 400


def test_report_row_cap_returns_413(client, monkeypatch) -> None:
    from app.config import settings

    for i in range(4):
        _record(query_id=f"q{i}", tenant_id="t1", user_id="u-alice")
    monkeypatch.setattr(settings, "report_row_cap", 2)
    resp = client.get("/v1/reports/privacy", headers=_h("ANALYST"))
    assert resp.status_code == 413


def test_report_invalid_format_returns_422(client) -> None:
    resp = client.get("/v1/reports/privacy?format=xml", headers=_h("ANALYST"))
    assert resp.status_code == 422
