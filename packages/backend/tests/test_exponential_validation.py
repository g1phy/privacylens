"""
Validation tests for MEDIAN / QUANTILE (Phase 3e).

These exercise the HTTP layer to confirm exponential-path rejections
produce HTTP 400 with a useful message:

  * Grouped MEDIAN / QUANTILE → rejected (narrow correctness).
  * Mixing MEDIAN / QUANTILE with other aggregations in one query → rejected.
  * Explicit ``privacy.mechanism=laplace | gaussian`` combined with
    MEDIAN / QUANTILE → rejected (can't quietly override semantics).
  * Explicit ``privacy.mechanism=exponential`` on a non-quantile query → rejected.
  * QUANTILE(col, q) with q ∉ (0, 1) → rejected.
  * MEDIAN / QUANTILE on a non-numeric or unbounded column → rejected.
  * Unknown mechanism names still reach Pydantic 422.
"""
from __future__ import annotations

import pathlib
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
    df = pd.DataFrame({
        "employee_id": range(1, 201),
        "department": ["Engineering"] * 200,
        "salary": [80_000.0] * 200,
        "age": [30] * 200,
        "year": [2023] * 200,
        "tenure_years": [5.0] * 200,
        "gender": ["M"] * 200,
        "location": ["New York"] * 200,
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


def _body(sql: str, *, epsilon: float = 1.0, mechanism: str = "auto",
          delta: float | None = None) -> dict:
    privacy: dict = {"epsilon": epsilon, "mechanism": mechanism}
    if delta is not None:
        privacy["delta"] = delta
    return {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": privacy,
        "options": {"async": False, "min_group_size": 5},
    }


def _error_message(response) -> str:
    body = response.json()
    if isinstance(body, dict):
        if "message" in body:
            return str(body["message"]).lower()
        if "detail" in body:
            return str(body["detail"]).lower()
    return str(body).lower()


def _headers(user: str) -> dict:
    return {"X-Tenant-Id": "t-exp-v", "X-User-Id": user}


# ─── Grouped rejection ───────────────────────────────────────────────────────


def test_grouped_median_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT department, MEDIAN(salary) FROM employees GROUP BY department"
        ),
        headers=_headers("u-v1"),
    )
    assert r.status_code == 400
    assert "group by" in _error_message(r)


def test_grouped_quantile_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT department, QUANTILE(salary, 0.5) FROM employees "
            "GROUP BY department"
        ),
        headers=_headers("u-v2"),
    )
    assert r.status_code == 400
    assert "group by" in _error_message(r)


# ─── Mixed aggregations rejection ───────────────────────────────────────────


def test_mixed_median_and_count_rejected(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*), MEDIAN(salary) FROM employees"),
        headers=_headers("u-v3"),
    )
    assert r.status_code == 400
    assert "cannot be combined" in _error_message(r)


def test_mixed_median_and_sum_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT SUM(salary), MEDIAN(salary) FROM employees"),
        headers=_headers("u-v4"),
    )
    assert r.status_code == 400


def test_two_quantiles_rejected(client: TestClient, demo_data) -> None:
    """Multiple quantile aggregations are refused — would double the
    privacy cost without a clear use-case in the MVP."""
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT QUANTILE(salary, 0.25), QUANTILE(salary, 0.75) FROM employees"
        ),
        headers=_headers("u-v5"),
    )
    assert r.status_code == 400


# ─── Explicit mechanism conflict ────────────────────────────────────────────


def test_median_with_explicit_laplace_rejected(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(salary) FROM employees", mechanism="laplace"),
        headers=_headers("u-v6"),
    )
    assert r.status_code == 400
    assert "exponential" in _error_message(r)


def test_median_with_explicit_gaussian_rejected(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT MEDIAN(salary) FROM employees",
            mechanism="gaussian", delta=1e-5,
        ),
        headers=_headers("u-v7"),
    )
    assert r.status_code == 400


def test_explicit_exponential_rejected_by_schema(
    client: TestClient, demo_data,
) -> None:
    """``privacy.mechanism`` is a closed enum ["auto", "laplace",
    "gaussian"]: "exponential" is chosen IMPLICITLY by using MEDIAN /
    QUANTILE, never as a user-supplied flag. Pydantic rejects the raw
    input with 422."""
    r = client.post(
        "/v1/queries",
        json=_body(
            "SELECT COUNT(*) FROM employees", mechanism="exponential",
        ),
        headers=_headers("u-v8"),
    )
    assert r.status_code == 422


# ─── q-range validation ─────────────────────────────────────────────────────


def test_quantile_q_zero_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT QUANTILE(salary, 0.0) FROM employees"),
        headers=_headers("u-v9"),
    )
    assert r.status_code == 400
    assert "quantile" in _error_message(r)


def test_quantile_q_one_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT QUANTILE(salary, 1.0) FROM employees"),
        headers=_headers("u-v10"),
    )
    assert r.status_code == 400


# ─── Column type / bounds validation ────────────────────────────────────────


def test_median_on_categorical_column_rejected(
    client: TestClient, demo_data,
) -> None:
    """Department is categorical → MEDIAN would be nonsense."""
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(department) FROM employees"),
        headers=_headers("u-v11"),
    )
    assert r.status_code == 400


def test_quantile_on_categorical_column_rejected(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT QUANTILE(gender, 0.5) FROM employees"),
        headers=_headers("u-v12"),
    )
    assert r.status_code == 400


def test_median_on_unknown_column_rejected(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_body("SELECT MEDIAN(not_a_column) FROM employees"),
        headers=_headers("u-v13"),
    )
    assert r.status_code == 400


# ─── Schema-level rejection for unknown mechanism names ─────────────────────


def test_unknown_mechanism_still_rejected_by_pydantic(
    client: TestClient, demo_data,
) -> None:
    """Regression from Phase 3d: mechanism Literal must continue to reject
    unknown values with a 422 from Pydantic."""
    r = client.post(
        "/v1/queries",
        json=_body("SELECT COUNT(*) FROM employees", mechanism="quantile_bogus"),
        headers=_headers("u-v14"),
    )
    assert r.status_code == 422


# ─── Async path validates identically to sync ───────────────────────────────


def test_async_median_explicit_laplace_rejected(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {
                "sql": "SELECT MEDIAN(salary) FROM employees",
                "sensitivity_hints": {},
            },
            "privacy": {"epsilon": 1.0, "mechanism": "laplace"},
            "options": {"async": True, "min_group_size": 5},
        },
        headers=_headers("u-v15"),
    )
    assert r.status_code == 400


def test_async_grouped_median_rejected(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {
                "sql": "SELECT department, MEDIAN(salary) FROM employees "
                       "GROUP BY department",
                "sensitivity_hints": {},
            },
            "privacy": {"epsilon": 1.0, "mechanism": "auto"},
            "options": {"async": True, "min_group_size": 5},
        },
        headers=_headers("u-v16"),
    )
    assert r.status_code == 400
