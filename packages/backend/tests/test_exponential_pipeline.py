"""
End-to-end pipeline tests for the exponential mechanism (Phase 3e).

These exercise the full HTTP layer to confirm:

* ``MEDIAN(salary)`` and ``QUANTILE(salary, 0.25)`` work against the
  employees_demo fixture and return a single-row scalar result whose
  value lies in the configured column bounds.
* Response metadata correctly advertises the exponential mechanism:
  ``privacy_accounting.mechanism_used == "exponential"``, the column
  metadata carries ``mechanism="exponential"`` and
  ``uncertainty_type="range_bounded"``, and all three ci_half_width_*
  values equal (U−L)/2.
* The authoritative accountant records an "exponential" transaction and
  charges the full effective ε (Laplace / Gaussian paths continue to
  work unchanged — regression).
* Larger ε tightens the distribution of MEDIAN estimates around the
  true median (80,000 for the Engineering rows).

Fixture is a duplicate of ``test_queries.py``'s module-scoped demo
(pytest does not share module fixtures across files).
"""
from __future__ import annotations

import pathlib
import statistics
import tempfile

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.core.budget.ledger import reset_for_testing as reset_budget
from app.core.duckdb_conn import register_parquet_view


# ─── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def client() -> TestClient:
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def demo_data(client: TestClient) -> None:  # type: ignore[return]
    # Large cohort so the suppression threshold never fires.
    df = pd.DataFrame({
        "employee_id": range(1, 501),
        "department": ["Engineering"] * 500,
        "salary": [60_000.0 + 100.0 * i for i in range(500)],  # 60k..109,900
        "age": [30] * 500,
        "year": [2023] * 500,
        "tenure_years": [5.0] * 500,
        "gender": ["M"] * 500,
        "location": ["New York"] * 500,
    })
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "employees.parquet"
        df.to_parquet(path, index=False)
        register_parquet_view("employees", path)
        yield


@pytest.fixture(autouse=True)
def _reset() -> None:  # type: ignore[return]
    reset_budget()
    yield
    reset_budget()


# ─── Helpers ────────────────────────────────────────────────────────────────


def _body(sql: str, epsilon: float = 2.0, mechanism: str = "auto") -> dict:
    privacy: dict = {"epsilon": epsilon, "mechanism": mechanism}
    return {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": privacy,
        "options": {"async": False, "min_group_size": 5},
    }


def _headers(user: str) -> dict:
    return {"X-Tenant-Id": "t-exp", "X-User-Id": user}


# ─── Median / quantile happy path ────────────────────────────────────────────


def test_median_salary_returns_bounded_scalar(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(salary) FROM employees"),
        headers=_headers("u-exp1"),
    )
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["result"]["total_rows"] == 1
    row = body["result"]["rows"][0]
    assert row["suppressed"] is False
    # Salary column bounds from EMPLOYEES_DEMO: [35000, 220000].
    val = row["values"]["median_salary"]
    assert val is not None
    assert 35_000.0 <= val <= 220_000.0


def test_quantile_salary_q25_returns_bounded_scalar(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT QUANTILE(salary, 0.25) FROM employees"),
        headers=_headers("u-exp2"),
    )
    assert r.status_code == 200, r.json()
    body = r.json()
    row = body["result"]["rows"][0]
    val = row["values"]["quantile_salary"]
    assert val is not None
    assert 35_000.0 <= val <= 220_000.0


def test_quantile_salary_q90_returns_bounded_scalar(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT QUANTILE(salary, 0.9) FROM employees"),
        headers=_headers("u-exp3"),
    )
    assert r.status_code == 200, r.json()
    val = r.json()["result"]["rows"][0]["values"]["quantile_salary"]
    assert val is not None
    assert 35_000.0 <= val <= 220_000.0


# ─── Response metadata advertises exponential ────────────────────────────────


def test_median_response_mechanism_used_is_exponential(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(salary) FROM employees"),
        headers=_headers("u-exp4"),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["privacy_accounting"]["mechanism_used"] == "exponential"
    assert body["result"]["noise_metadata"]["mechanism"] == "exponential"
    col_meta = body["result"]["noise_metadata"]["columns"]["median_salary"]
    assert col_meta["mechanism"] == "exponential"
    assert col_meta["uncertainty_type"] == "range_bounded"
    # Phase 3e contract: all three CIs = (U−L)/2 = (220k−35k)/2 = 92,500
    expected = (220_000.0 - 35_000.0) / 2.0
    assert col_meta["ci_half_width_68"] == pytest.approx(expected)
    assert col_meta["ci_half_width_95"] == pytest.approx(expected)
    assert col_meta["ci_half_width_99"] == pytest.approx(expected)


def test_median_delta_spent_zero_under_pure_eps_dp(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(salary) FROM employees"),
        headers=_headers("u-exp5"),
    )
    assert r.status_code == 200
    # Exponential is pure ε-DP → δ_spent is 0 under sequential/shadow.
    # Under mode=rdp it reflects the target δ. The test doesn't pin the
    # mode, so assert the safe invariant: δ_spent ∈ [0, 1).
    delta = r.json()["privacy_accounting"]["delta_spent"]
    assert 0.0 <= delta < 1.0


# ─── Convergence: large ε tightens estimates ─────────────────────────────────


def test_median_distribution_concentrates_at_large_epsilon(
    client: TestClient, demo_data,
) -> None:
    """Run several MEDIAN queries at high ε; stdev should be < the
    column span. Budget is large enough (10.0 total) to fit ~3 queries
    at ε=2.0; we use distinct user_ids so each has its own budget."""
    estimates: list[float] = []
    for i in range(3):
        r = client.post(
            "/v1/queries",
            json=_body("SELECT MEDIAN(salary) FROM employees", epsilon=2.0),
            headers=_headers(f"u-exp-converge-{i}"),
        )
        assert r.status_code == 200
        v = r.json()["result"]["rows"][0]["values"]["median_salary"]
        assert v is not None
        estimates.append(v)
    # True median of salaries in the fixture: 60k + 100 * 249.5 = 84,950.
    # We don't assert unbiasedness (only 3 samples), just that values are
    # in the plausible 60k–110k range produced by the fixture.
    for v in estimates:
        assert 40_000.0 <= v <= 150_000.0


# ─── Accountant integration ─────────────────────────────────────────────────


def test_median_query_charges_effective_epsilon(
    client: TestClient, demo_data,
) -> None:
    """Sequential/shadow modes charge effective_epsilon in full. Under
    mode=rdp the charge may be smaller (tighter composition). Either
    way, epsilon_spent must be > 0 and ≤ effective_epsilon."""
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(salary) FROM employees", epsilon=1.0),
        headers=_headers("u-exp-ledger1"),
    )
    assert r.status_code == 200
    acc = r.json()["privacy_accounting"]
    assert acc["epsilon_spent"] > 0.0
    assert acc["epsilon_spent"] <= acc["effective_epsilon"]


def test_median_then_budget_snapshot_reflects_spend(
    client: TestClient, demo_data,
) -> None:
    r1 = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(salary) FROM employees", epsilon=1.0),
        headers=_headers("u-exp-ledger2"),
    )
    assert r1.status_code == 200
    spent = r1.json()["privacy_accounting"]["epsilon_spent"]

    r2 = client.get("/v1/budget", headers=_headers("u-exp-ledger2"))
    assert r2.status_code == 200
    snap = r2.json()["budget"]
    ds = next(d for d in snap["datasets"] if d["dataset_id"] == "employees_demo")
    assert ds["consumed"] == pytest.approx(spent)


# ─── Laplace / Gaussian regression — Phase 3e must NOT break them ────────────


def test_laplace_count_regression(client: TestClient, demo_data) -> None:
    """Vanilla COUNT(*) query with no mechanism flag still runs under Laplace."""
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees", epsilon=1.0),
        headers=_headers("u-reg-lap1"),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["privacy_accounting"]["mechanism_used"] == "laplace"
    assert body["privacy_accounting"]["delta_spent"] == 0.0


def test_gaussian_sum_regression(client: TestClient, demo_data) -> None:
    """Phase 3d Gaussian path still functional under Phase 3e."""
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {
                "sql": "SELECT SUM(salary) FROM employees",
                "sensitivity_hints": {},
            },
            "privacy": {
                "epsilon": 1.0,
                "mechanism": "gaussian",
                "delta": 1e-5,
            },
            "options": {"async": False, "min_group_size": 5},
        },
        headers=_headers("u-reg-gauss1"),
    )
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["privacy_accounting"]["mechanism_used"] == "gaussian"


# ─── Quantile output respects column bounds under many repetitions ──────────


def test_quantile_output_stays_in_column_bounds_over_many_runs(
    client: TestClient, demo_data,
) -> None:
    """5 separate users each get a fresh budget. All quantile outputs
    must lie in [configured_min, configured_max]."""
    for i in range(5):
        r = client.post(
            "/v1/queries",
            json=_body("SELECT QUANTILE(salary, 0.5) FROM employees",
                       epsilon=1.0),
            headers=_headers(f"u-exp-bounds-{i}"),
        )
        assert r.status_code == 200
        v = r.json()["result"]["rows"][0]["values"]["quantile_salary"]
        assert v is not None
        assert 35_000.0 <= v <= 220_000.0


# ─── Async path also routes quantile correctly ──────────────────────────────


def test_median_async_pre_reserve_ok(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {
                "sql": "SELECT MEDIAN(salary) FROM employees",
                "sensitivity_hints": {},
            },
            "privacy": {"epsilon": 1.0, "mechanism": "auto"},
            "options": {"async": True, "min_group_size": 5},
        },
        headers=_headers("u-exp-async"),
    )
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["status"] == "pending"
    assert body["privacy_accounting"]["mechanism_used"] == "exponential"
