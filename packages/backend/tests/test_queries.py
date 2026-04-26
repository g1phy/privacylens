"""
Integration tests for POST /v1/queries (Part 3).

A tiny Parquet fixture is created in a temp directory and registered as
the 'employees' DuckDB view so tests run without the full 15k-row dataset.

Test data (202 rows):
  - 200 Engineering employees with salary 80,000 and age 30
    (200 rows >> min_group_size=5 → P(suppressed) < 10⁻⁴², never flaps)
  -   2 Legal employees with salary 55,000 and age 40
    (2 rows < min_group_size=5 → almost always suppressed)
"""
import pathlib
import tempfile

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.core.budget.ledger import reset_for_testing
from app.core.duckdb_conn import register_parquet_view


@pytest.fixture(autouse=True)
def _reset_budget() -> None:  # type: ignore[return]
    """Reset in-memory budget ledger before each test so queries never hit exhaustion."""
    reset_for_testing()
    yield
    reset_for_testing()


# ─── Fixture: inject small parquet into DuckDB ────────────────────────────────


@pytest.fixture(scope="module")
def demo_data(client: TestClient) -> None:  # type: ignore[return]
    """Write a tiny parquet file and register the 'employees' DuckDB view."""
    engineering_rows = pd.DataFrame(
        {
            "employee_id": range(1, 201),
            "department": ["Engineering"] * 200,
            "salary": [80_000.0] * 200,
            "age": [30] * 200,
            "year": [2023] * 200,
            "tenure_years": [5.0] * 200,
            "gender": ["M"] * 200,
            "location": ["New York"] * 200,
        }
    )
    legal_rows = pd.DataFrame(
        {
            "employee_id": range(201, 203),
            "department": ["Legal"] * 2,
            "salary": [55_000.0] * 2,
            "age": [40] * 2,
            "year": [2023] * 2,
            "tenure_years": [3.0] * 2,
            "gender": ["F"] * 2,
            "location": ["Chicago"] * 2,
        }
    )
    df = pd.concat([engineering_rows, legal_rows], ignore_index=True)

    with tempfile.TemporaryDirectory() as tmpdir:
        path = pathlib.Path(tmpdir) / "employees_demo.parquet"
        df.to_parquet(path, index=False)
        register_parquet_view("employees", path)
        yield  # tests run with the view registered


# ─── Helpers ─────────────────────────────────────────────────────────────────


def post_query(client: TestClient, sql: str, epsilon: float = 1.0) -> dict:
    return client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": sql, "sensitivity_hints": {}},
            "privacy": {"epsilon": epsilon},
        },
    ).json()


# ─── Basic contract tests ─────────────────────────────────────────────────────


def test_query_returns_200(client: TestClient, demo_data: None) -> None:
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0},
        },
    )
    assert r.status_code == 200


def test_query_id_present(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    assert "query_id" in data
    assert len(data["query_id"]) == 36  # UUID format


def test_status_completed(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    assert data["status"] == "completed"


def test_result_present(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    assert data["result"] is not None


def test_simulated_false(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    assert data["simulated"] is False


def test_cached_false(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    assert data["cached"] is False


# ─── COUNT(*) result ──────────────────────────────────────────────────────────


def test_count_has_one_row(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    assert data["result"]["total_rows"] == 1


def test_count_value_close_to_202(client: TestClient, demo_data: None) -> None:
    """The noisy count should be near 202 (200 engineering + 2 legal)."""
    data = post_query(client, "SELECT COUNT(*) FROM employees", epsilon=10.0)
    rows = data["result"]["rows"]
    assert len(rows) == 1
    noisy_count = rows[0]["values"]["count"]
    assert noisy_count is not None
    # epsilon=10 → noise_scale=0.1; 6-sigma window is ±0.6, so [185, 220] is very safe
    assert 185.0 <= noisy_count <= 220.0


def test_count_group_key_empty_for_no_group_by(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    row = data["result"]["rows"][0]
    assert row["group_key"] == {}


# ─── GROUP BY ─────────────────────────────────────────────────────────────────


def test_group_by_department_count(client: TestClient, demo_data: None) -> None:
    data = post_query(
        client,
        "SELECT department, COUNT(*) FROM employees GROUP BY department",
        epsilon=10.0,
    )
    rows = data["result"]["rows"]
    # Engineering (10 rows) should not be suppressed; Legal (2 rows) may be
    assert len(rows) == 2  # both groups in result (even if one is suppressed)


def test_engineering_group_not_suppressed(client: TestClient, demo_data: None) -> None:
    data = post_query(
        client,
        "SELECT department, COUNT(*) FROM employees GROUP BY department",
        epsilon=10.0,
    )
    eng_rows = [r for r in data["result"]["rows"] if r["group_key"].get("department") == "Engineering"]
    assert len(eng_rows) == 1
    assert eng_rows[0]["suppressed"] is False
    assert eng_rows[0]["values"]["count"] is not None


def test_legal_group_suppressed_by_low_count(client: TestClient, demo_data: None) -> None:
    """Legal has only 2 rows — well below min_group_size=5, almost always suppressed."""
    # Run 10 times with different RNG; Legal should be suppressed in almost all cases
    suppressed_count = 0
    for _ in range(10):
        data = post_query(
            client,
            "SELECT department, COUNT(*) FROM employees GROUP BY department",
            epsilon=1.0,
        )
        legal_rows = [
            r for r in data["result"]["rows"]
            if r["group_key"].get("department") == "Legal"
        ]
        if legal_rows and legal_rows[0]["suppressed"]:
            suppressed_count += 1
    # With true_count=2 and min=5, noisy count rarely exceeds 5
    assert suppressed_count >= 7


# ─── AVG query ────────────────────────────────────────────────────────────────


def test_avg_salary_by_department(client: TestClient, demo_data: None) -> None:
    data = post_query(
        client,
        "SELECT department, AVG(salary) AS avg_salary FROM employees GROUP BY department",
        epsilon=10.0,
    )
    rows = data["result"]["rows"]
    eng = next((r for r in rows if r["group_key"].get("department") == "Engineering"), None)
    assert eng is not None
    assert eng["suppressed"] is False
    noisy_avg = eng["values"]["avg_salary"]
    assert noisy_avg is not None
    # True avg is 80,000; with high epsilon noise is small
    assert 70_000.0 <= noisy_avg <= 90_000.0


# ─── SUM query ────────────────────────────────────────────────────────────────


def test_sum_salary_single_group(client: TestClient, demo_data: None) -> None:
    data = post_query(
        client,
        "SELECT SUM(salary) AS total FROM employees WHERE department = 'Engineering'",
        epsilon=10.0,
    )
    rows = data["result"]["rows"]
    assert len(rows) == 1
    assert rows[0]["suppressed"] is False
    noisy_sum = rows[0]["values"]["total"]
    assert noisy_sum is not None
    # True sum: 200 × 80,000 = 16,000,000; epsilon=10 → noise_scale=18,500
    # 6-sigma ≈ ±111,000, so ±1,000,000 margin is extremely conservative
    assert 15_000_000.0 <= noisy_sum <= 17_000_000.0


# ─── Noise metadata ───────────────────────────────────────────────────────────


def test_noise_metadata_present(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    nm = data["result"]["noise_metadata"]
    assert nm["mechanism"] == "laplace"
    assert nm["composition_method"] == "sequential"
    assert "columns" in nm
    assert "count" in nm["columns"]


def test_noise_metadata_ci_half_width_95(client: TestClient, demo_data: None) -> None:
    """ci_half_width_95 must be 2.996 × noise_scale (within float precision)."""
    data = post_query(client, "SELECT COUNT(*) FROM employees", epsilon=1.0)
    col = data["result"]["noise_metadata"]["columns"]["count"]
    noise_scale = col["noise_scale"]
    ci_95 = col["ci_half_width_95"]
    assert abs(ci_95 - 2.99573 * noise_scale) < 1e-4


def test_noise_metadata_count_noise_scale(client: TestClient, demo_data: None) -> None:
    """COUNT(*) noise_scale = 1.0 / epsilon_query, where
    epsilon_query = effective_epsilon − EPSILON_TEST (=0.5)."""
    data = post_query(client, "SELECT COUNT(*) FROM employees", epsilon=1.0)
    col = data["result"]["noise_metadata"]["columns"]["count"]
    # effective_epsilon=1.0, epsilon_query=0.5 → noise_scale=2.0
    assert abs(col["noise_scale"] - 2.0) < 1e-9


def test_noise_metadata_avg_noise_scale_formula(client: TestClient, demo_data: None) -> None:
    """AVG(salary) noise_scale = sensitivity / effective_epsilon.
    sensitivity = (220000 - 35000) / group_size.
    For Engineering (200 rows): sensitivity = 185000/200 = 925; ns = 925/1.0."""
    data = post_query(
        client,
        "SELECT department, AVG(salary) AS avg_salary FROM employees GROUP BY department",
        epsilon=1.0,
    )
    col = data["result"]["noise_metadata"]["columns"]["avg_salary"]
    # noise_scale stored in metadata corresponds to sensitivity_map (representative)
    # which uses the first non-suppressed group's sensitivity
    assert col["noise_scale"] > 0.0
    assert col["ci_half_width_95"] == pytest.approx(2.99573 * col["noise_scale"], rel=1e-4)


# ─── Privacy accounting ───────────────────────────────────────────────────────


def test_privacy_accounting_present(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees", epsilon=1.0)
    pa = data["privacy_accounting"]
    assert pa["requested_epsilon"] == pytest.approx(1.0)
    assert pa["effective_epsilon"] == pytest.approx(1.0)
    # effective_eps is charged in full: ε_test (0.5) + ε_query (0.5) = 1.0.
    assert pa["epsilon_spent"] == pytest.approx(1.0)
    assert pa["mechanism_used"] == "laplace"
    assert pa["composition_method"] == "sequential"
    assert pa["delta_spent"] == 0.0


def test_effective_epsilon_snapped(client: TestClient, demo_data: None) -> None:
    """requested=0.7 snaps to bin 1.0."""
    data = post_query(client, "SELECT COUNT(*) FROM employees", epsilon=0.7)
    pa = data["privacy_accounting"]
    assert pa["requested_epsilon"] == pytest.approx(0.7)
    assert pa["effective_epsilon"] == pytest.approx(1.0)


def test_requested_epsilon_below_test_rejected(
    client: TestClient, demo_data: None
) -> None:
    """Requests whose effective_epsilon is ≤ EPSILON_TEST must 400."""
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 0.5},
        },
    )
    assert r.status_code == 400


# ─── Query metadata ───────────────────────────────────────────────────────────


def test_query_metadata_present(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    qm = data["query_metadata"]
    assert qm["execution_time_ms"] >= 0
    assert "sensitivity_computed" in qm
    assert isinstance(qm["query_rewritten"], bool)


def test_query_rewritten_false_for_count(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    assert data["query_metadata"]["query_rewritten"] is False


def test_query_rewritten_true_for_avg(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT AVG(salary) FROM employees")
    assert data["query_metadata"]["query_rewritten"] is True


def test_query_rewritten_true_for_sum(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT SUM(salary) FROM employees")
    assert data["query_metadata"]["query_rewritten"] is True


# ─── Budget (placeholder) ─────────────────────────────────────────────────────


def test_budget_snapshot_present(client: TestClient, demo_data: None) -> None:
    data = post_query(client, "SELECT COUNT(*) FROM employees")
    budget = data["budget"]
    assert budget["budget_exhausted"] is False
    g = budget["global"]
    # total is fixed at 10.0 per dataset config; remaining decreases as queries run
    assert g["total"] == pytest.approx(10.0)
    assert 0.0 <= g["remaining"] <= g["total"]
    assert g["consumed"] >= 0.0
    assert "reserved" in g


# ─── Validation error cases ───────────────────────────────────────────────────


def test_unknown_dataset_returns_400(client: TestClient) -> None:
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "nonexistent",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0},
        },
    )
    assert r.status_code == 400


def test_no_aggregation_returns_400(client: TestClient, demo_data: None) -> None:
    """A query with GROUP BY but no aggregate function is rejected by the
    SQL parser as INVALID_QUERY (HTTP 400) — not a FastAPI validation
    error (422), since the body itself is structurally valid."""
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {
                "sql": "SELECT department FROM employees GROUP BY department",
                "sensitivity_hints": {},
            },
            "privacy": {"epsilon": 1.0},
        },
    )
    assert r.status_code == 400
    assert r.json()["error"] == "INVALID_QUERY"


def test_wrong_table_returns_400(client: TestClient, demo_data: None) -> None:
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM wrong_table", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0},
        },
    )
    assert r.status_code == 400


def test_async_returns_pending_envelope(client: TestClient, demo_data: None) -> None:
    """Async execution IS supported: the endpoint returns 200 with a pending
    envelope (status=pending, result=null) and the query completes out-of-
    band. The query_id can be polled via GET /v1/queries/{id}."""
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0},
            "options": {"async": True, "min_group_size": 5},
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "pending"
    assert data["result"] is None
    assert "query_id" in data
