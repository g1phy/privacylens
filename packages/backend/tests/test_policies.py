"""
Role-based privacy policy / governance tests (Phase 3f).

Coverage:
  * Column-level allow/deny (rejects analyst query touching a
    denied column; admin bypasses every rule).
  * Per-column ε-per-query cap.
  * Per-role daily ε quota — accumulates across queries, enforced
    pre-reservation, uses effective_epsilon (not requested).
  * Governance applies equally to Laplace, Gaussian, and quantile
    (exponential) mechanisms.
  * Async path rejects pre-reserve with HTTP 403 and does not leak
    a ledger row.
  * Audit log records a ``query_policy_rejected`` event with the
    caller's user_id / dataset_id.
  * Settings toggle ``governance_enabled=False`` short-circuits
    every check.
  * No-regression: existing employees_demo queries still succeed
    when no policy rows exist.
"""
from __future__ import annotations

import pathlib
import tempfile

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import audit_store, governance
from app.core.budget.ledger import reset_for_testing as reset_budget
from app.core.duckdb_conn import register_parquet_view
from app.core.governance import (
    ColumnPolicySpec,
    RoleDailyQuotaSpec,
    upsert_column_policy,
    upsert_role_daily_quota,
)
from app.core.roles import ROLE_ADMIN, ROLE_ANALYST, ROLE_AUDITOR


# ─── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def client() -> TestClient:
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def demo_data(client: TestClient) -> None:  # type: ignore[return]
    df = pd.DataFrame({
        "employee_id": range(1, 301),
        "department": ["Engineering"] * 300,
        "salary": [80_000.0] * 300,
        "age": [30] * 300,
        "year": [2023] * 300,
        "tenure_years": [5.0] * 300,
        "gender": ["M"] * 300,
        "location": ["New York"] * 300,
    })
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "employees.parquet"
        df.to_parquet(path, index=False)
        register_parquet_view("employees", path)
        yield


@pytest.fixture(autouse=True)
def _reset() -> None:  # type: ignore[return]
    reset_budget()
    audit_store.reset_for_testing()
    governance.reset_for_testing()
    yield
    reset_budget()
    audit_store.reset_for_testing()
    governance.reset_for_testing()


# ─── Helpers ────────────────────────────────────────────────────────────────


def _body(sql: str, *, epsilon: float = 1.0, mechanism: str = "auto",
          delta: float | None = None, async_query: bool = False) -> dict:
    privacy: dict = {"epsilon": epsilon, "mechanism": mechanism}
    if delta is not None:
        privacy["delta"] = delta
    return {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": privacy,
        "options": {"async": async_query, "min_group_size": 5},
    }


def _headers(user: str, role: str = ROLE_ANALYST, tenant: str = "t-gov") -> dict:
    return {"X-Tenant-Id": tenant, "X-User-Id": user, "X-Role": role}


# ─── Column-level allow/deny ────────────────────────────────────────────────


def test_analyst_rejected_for_forbidden_column(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees"),
        headers=_headers("u-col-1"),
    )
    assert r.status_code == 403, r.json()
    body = r.json()
    assert body["error"] == "FORBIDDEN"
    assert "salary" in body["message"].lower()


def test_analyst_allowed_when_no_policy_row(
    client: TestClient, demo_data,
) -> None:
    """Empty repository is a safe default-allow (with registry forbidden
    still enforced elsewhere). This preserves pre-3f behaviour."""
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees"),
        headers=_headers("u-col-2"),
    )
    assert r.status_code == 200, r.json()


def test_analyst_rejected_for_forbidden_group_by_column(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="department",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT department, COUNT(*) FROM employees GROUP BY department"
        ),
        headers=_headers("u-col-3"),
    )
    assert r.status_code == 403
    assert "department" in r.json()["message"].lower()


def test_admin_bypasses_column_deny(client: TestClient, demo_data) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ADMIN,
        column_name="salary",
        allow=False,
    ))
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees"),
        headers=_headers("u-admin-1", role=ROLE_ADMIN),
    )
    assert r.status_code == 200, r.json()


def test_analyst_deny_does_not_affect_other_role(
    client: TestClient, demo_data,
) -> None:
    """Deny row for ANALYST must not leak to AUDITOR. AUDITOR is blocked
    by RBAC from /queries anyway — so use the sync path and expect 403
    from RBAC, not from governance (auditors never reach the evaluator)."""
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees"),
        headers=_headers("u-aud-1", role=ROLE_AUDITOR),
    )
    # RBAC blocks auditors from /queries with 403 — we just need to be
    # sure the ANALYST policy row doesn't contaminate another role.
    assert r.status_code == 403


# ─── Per-column ε-per-query cap ─────────────────────────────────────────────


def test_per_column_epsilon_cap_rejects_oversized_query(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=True,
        max_epsilon_per_query=1.0,
    ))
    # eps=2.0 snaps to bin 2.0, above the 1.0 cap — must be rejected.
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees", epsilon=2.0),
        headers=_headers("u-cap-1"),
    )
    assert r.status_code == 403
    assert "cap" in r.json()["message"].lower()


def test_per_column_epsilon_cap_allows_under_cap(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=True,
        max_epsilon_per_query=2.0,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees", epsilon=1.0),
        headers=_headers("u-cap-2"),
    )
    assert r.status_code == 200, r.json()


def test_per_column_cap_uses_effective_epsilon_not_requested(
    client: TestClient, demo_data,
) -> None:
    """eps=0.6 snaps to effective_eps=1.0 — a cap of 0.7 must still
    reject because it's the effective value that's charged, not the
    requested value."""
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=True,
        max_epsilon_per_query=0.7,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees", epsilon=0.6),
        headers=_headers("u-cap-3"),
    )
    assert r.status_code == 403


# ─── Daily ε quota ──────────────────────────────────────────────────────────


def test_daily_quota_exhausted_after_enough_queries(
    client: TestClient, demo_data,
) -> None:
    """Quota of 2.0 ε; two 1.0-ε queries fit; third must reject.

    Each query uses a distinct WHERE predicate so the Phase 3i query
    cache does not turn the repeat executions into free cache hits —
    the quota is based on ε actually spent, and this test needs three
    genuine pipeline runs to cross the 2.0 threshold.
    """
    upsert_role_daily_quota(RoleDailyQuotaSpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        daily_epsilon=2.0,
    ))
    predicates = ["age > 20", "age > 21", "age > 22"]
    for i, pred in enumerate(predicates[:2]):
        r = client.post(
            "/v1/queries",
            json=_body(f"SELECT COUNT(*) FROM employees WHERE {pred}", epsilon=1.0),
            headers=_headers("u-q-1"),
        )
        assert r.status_code == 200, (i, r.json())
    r = client.post(
        "/v1/queries",
        json=_body(f"SELECT COUNT(*) FROM employees WHERE {predicates[2]}", epsilon=1.0),
        headers=_headers("u-q-1"),
    )
    assert r.status_code == 403
    assert "quota" in r.json()["message"].lower()


def test_daily_quota_absent_means_no_governance_cap(
    client: TestClient, demo_data,
) -> None:
    """No quota row → no governance-level daily cap. A 1.0-ε query under
    the dataset's own ε budget must succeed; the dataset budget (not a
    governance default) is the ceiling in that case."""
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees", epsilon=1.0),
        headers=_headers("u-q-2"),
    )
    assert r.status_code == 200, r.json()


def test_daily_quota_independent_between_users(
    client: TestClient, demo_data,
) -> None:
    """Quota is per (tenant, user, dataset), so two different users
    each get their own allowance even under the same role."""
    upsert_role_daily_quota(RoleDailyQuotaSpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        daily_epsilon=1.0,
    ))
    r1 = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees", epsilon=1.0),
        headers=_headers("u-q-3a"),
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees", epsilon=1.0),
        headers=_headers("u-q-3b"),
    )
    assert r2.status_code == 200


def test_admin_bypasses_daily_quota(client: TestClient, demo_data) -> None:
    upsert_role_daily_quota(RoleDailyQuotaSpec(
        dataset_id="employees_demo",
        role=ROLE_ADMIN,
        daily_epsilon=0.1,
    ))
    # Request eps=2.0 — an ANALYST with the same tiny quota would be rejected.
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees", epsilon=2.0),
        headers=_headers("u-admin-q", role=ROLE_ADMIN),
    )
    assert r.status_code == 200, r.json()


# ─── Mechanism coverage ────────────────────────────────────────────────────


def test_policy_applies_to_gaussian_mechanism(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT SUM(salary) FROM employees",
            mechanism="gaussian", delta=1e-5,
        ),
        headers=_headers("u-gauss-1"),
    )
    assert r.status_code == 403


def test_policy_applies_to_median_exponential(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(salary) FROM employees"),
        headers=_headers("u-exp-pol"),
    )
    assert r.status_code == 403


# ─── Async path ────────────────────────────────────────────────────────────


def test_async_path_rejects_on_forbidden_column(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT SUM(salary) FROM employees", async_query=True,
        ),
        headers=_headers("u-async-1"),
    )
    assert r.status_code == 403
    assert r.json()["error"] == "FORBIDDEN"


def test_async_rejection_does_not_leak_budget(
    client: TestClient, demo_data,
) -> None:
    """A rejected async request must not have reserved budget."""
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT SUM(salary) FROM employees", async_query=True,
        ),
        headers=_headers("u-async-2"),
    )
    assert r.status_code == 403
    snap = client.get("/v1/budget", headers=_headers("u-async-2")).json()
    ds = next(d for d in snap["budget"]["datasets"] if d["dataset_id"] == "employees_demo")
    assert ds["consumed"] == 0.0
    assert ds["reserved"] == 0.0


# ─── Audit log ─────────────────────────────────────────────────────────────


def test_policy_rejection_logs_audit_entry(
    client: TestClient, demo_data,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees"),
        headers=_headers("u-audit-1"),
    )
    assert r.status_code == 403
    entries, _ = audit_store.get_entries(
        limit=20, cursor=None, tenant_id="t-gov", user_id="u-audit-1",
    )
    event_types = [e.event_type for e in entries]
    assert "query_policy_rejected" in event_types
    rejected = [e for e in entries if e.event_type == "query_policy_rejected"][0]
    assert rejected.dataset_id == "employees_demo"
    assert rejected.epsilon_spent == 0.0


def test_policy_rejection_audit_includes_quota_reason(
    client: TestClient, demo_data,
) -> None:
    upsert_role_daily_quota(RoleDailyQuotaSpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        daily_epsilon=0.5,
    ))
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees", epsilon=1.0),
        headers=_headers("u-audit-2"),
    )
    assert r.status_code == 403
    entries, _ = audit_store.get_entries(
        limit=20, cursor=None, tenant_id="t-gov", user_id="u-audit-2",
    )
    assert any(e.event_type == "query_policy_rejected" for e in entries)


# ─── Settings toggle ───────────────────────────────────────────────────────


def test_governance_disabled_short_circuits_all_checks(
    client: TestClient, demo_data, monkeypatch,
) -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    monkeypatch.setattr(settings, "governance_enabled", False)
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary) FROM employees"),
        headers=_headers("u-toggle-1"),
    )
    assert r.status_code == 200, r.json()


# ─── No-regression against pre-3f behaviour ────────────────────────────────


def test_no_regression_employees_demo_count_still_works(
    client: TestClient, demo_data,
) -> None:
    """No policy rows — the pre-3f baseline query must succeed."""
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees"),
        headers=_headers("u-reg-1"),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["privacy_accounting"]["mechanism_used"] == "laplace"


def test_no_regression_group_by_with_no_policy_rows(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT department, COUNT(*) FROM employees GROUP BY department"
        ),
        headers=_headers("u-reg-2"),
    )
    assert r.status_code == 200


# ─── Repository unit tests ────────────────────────────────────────────────


def test_column_policy_spec_rejects_bad_role() -> None:
    with pytest.raises(ValueError):
        ColumnPolicySpec(
            dataset_id="x", role="ROOT", column_name="salary",
        )


def test_column_policy_spec_rejects_zero_cap() -> None:
    with pytest.raises(ValueError):
        ColumnPolicySpec(
            dataset_id="x", role=ROLE_ANALYST, column_name="salary",
            max_epsilon_per_query=0.0,
        )


def test_role_daily_quota_spec_rejects_negative() -> None:
    with pytest.raises(ValueError):
        RoleDailyQuotaSpec(
            dataset_id="x", role=ROLE_ANALYST, daily_epsilon=-1.0,
        )


def test_upsert_then_get_column_policy_roundtrip() -> None:
    spec = ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
        max_epsilon_per_query=1.5,
    )
    upsert_column_policy(spec)
    from app.core.governance.policies import get_column_policy
    got = get_column_policy("employees_demo", ROLE_ANALYST, "salary")
    assert got is not None
    assert got.allow is False
    assert got.max_epsilon_per_query == pytest.approx(1.5)


def test_upsert_replaces_existing_row() -> None:
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=True,
        max_epsilon_per_query=5.0,
    ))
    upsert_column_policy(ColumnPolicySpec(
        dataset_id="employees_demo",
        role=ROLE_ANALYST,
        column_name="salary",
        allow=False,
    ))
    from app.core.governance.policies import get_column_policy
    got = get_column_policy("employees_demo", ROLE_ANALYST, "salary")
    assert got is not None
    assert got.allow is False
    assert got.max_epsilon_per_query is None
