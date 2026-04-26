"""
Integration tests — full API surface coverage (Part 8).

Tests run against the real FastAPI app using TestClient.
A tiny Parquet fixture (same as test_queries.py) is injected into DuckDB
so tests never require the full 15 k-row demo file.

Sections:
  1. Health
  2. GET /v1/datasets
  3. GET /v1/datasets/{id}/schema
  4. POST /v1/queries — sync execution (COUNT, GROUP BY, suppression)
  5. POST /v1/queries — budget exhaustion → 402
  6. POST /v1/queries — validation errors
  7. POST /v1/queries — async path returns pending envelope
  8. POST /v1/queries/simulate
  9. GET /v1/budget
  10. POST /v1/queries/preview-cohort
  11. GET /v1/audit
  12. GET /v1/queries/{id}
  13. Attack detection (differencing flag)
"""
from __future__ import annotations

import pathlib
import tempfile

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.core import audit_store
from app.core.attack import detector as attack_detector
from app.core.budget.ledger import reset_for_testing as reset_budget
from app.core.dp_engine import pipeline as dp_pipeline
from app.core.duckdb_conn import register_parquet_view
from app.api.queries import reset_sim_cache_for_testing


# ─── Shared client ─────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def client() -> TestClient:
    from app.main import app
    with TestClient(app) as c:
        yield c


# ─── State-reset fixtures (autouse per test function) ─────────────────────────


@pytest.fixture(autouse=True)
def _reset_all_state():
    reset_budget()
    audit_store.reset_for_testing()
    attack_detector.reset_for_testing()
    reset_sim_cache_for_testing()
    yield
    reset_budget()
    audit_store.reset_for_testing()
    attack_detector.reset_for_testing()
    reset_sim_cache_for_testing()


# ─── Tiny Parquet dataset for execution tests ─────────────────────────────────


@pytest.fixture(scope="module")
def demo_data(client: TestClient):  # type: ignore[return]
    """Register a tiny 'employees' DuckDB view (202 rows)."""
    engineering = pd.DataFrame({
        "employee_id": range(1, 201),
        "department":  ["Engineering"] * 200,
        "salary":      [80_000] * 200,
        "age":         [30] * 200,
        "year":        [2023] * 200,
        "tenure_years":[5.0] * 200,
        "gender":      ["M"] * 200,
        "location":    ["New York"] * 200,
    })
    legal = pd.DataFrame({
        "employee_id": range(201, 203),
        "department":  ["Legal"] * 2,
        "salary":      [55_000] * 2,
        "age":         [40] * 2,
        "year":        [2023] * 2,
        "tenure_years":[3.0] * 2,
        "gender":      ["F"] * 2,
        "location":    ["Chicago"] * 2,
    })
    df = pd.concat([engineering, legal], ignore_index=True)
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "employees.parquet"
        df.to_parquet(path, index=False)
        register_parquet_view("employees", path)
        yield  # tests run with the parquet still on disk — the view is lazy


# ─── 1. Health ─────────────────────────────────────────────────────────────────


def test_health(client: TestClient):
    r = client.get("/v1/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


# ─── 2. GET /v1/datasets ───────────────────────────────────────────────────────


def test_list_datasets_status(client: TestClient):
    r = client.get("/v1/datasets")
    assert r.status_code == 200


def test_list_datasets_structure(client: TestClient):
    data = client.get("/v1/datasets").json()
    assert "datasets" in data
    assert isinstance(data["datasets"], list)
    assert len(data["datasets"]) >= 1


def test_list_datasets_employees_demo(client: TestClient):
    datasets = client.get("/v1/datasets").json()["datasets"]
    assert any(d["dataset_id"] == "employees_demo" for d in datasets)


def test_list_datasets_fields(client: TestClient):
    datasets = client.get("/v1/datasets").json()["datasets"]
    ds = next(d for d in datasets if d["dataset_id"] == "employees_demo")
    assert ds["display_name"] == "Employees Demo"
    assert ds["row_count_approx"] == 15_000
    assert ds["epsilon_budget_total"] == 10.0
    assert ds["min_group_size"] == 5
    assert set(ds["allowed_aggregations"]) == {
        "count", "sum", "mean", "histogram", "median", "quantile",
    }


# ─── 3. GET /v1/datasets/{id}/schema ──────────────────────────────────────────


def test_schema_status(client: TestClient):
    r = client.get("/v1/datasets/employees_demo/schema")
    assert r.status_code == 200


def test_schema_dataset_id(client: TestClient):
    data = client.get("/v1/datasets/employees_demo/schema").json()
    assert data["dataset_id"] == "employees_demo"


def test_schema_table_name_exposed(client: TestClient):
    """table_name must be in the schema response (added in Part 6 for QueryBuilder)."""
    data = client.get("/v1/datasets/employees_demo/schema").json()
    assert "table_name" in data
    assert data["table_name"] == "employees"


def test_schema_column_names(client: TestClient):
    data = client.get("/v1/datasets/employees_demo/schema").json()
    names = {c["name"] for c in data["columns"]}
    expected = {
        "employee_id", "department", "salary", "age",
        "year", "tenure_years", "gender", "location",
    }
    assert names == expected


def test_schema_salary_bounds(client: TestClient):
    data = client.get("/v1/datasets/employees_demo/schema").json()
    salary = next(c for c in data["columns"] if c["name"] == "salary")
    assert salary["type"] == "numeric"
    assert salary["configured_min"] == 35_000.0
    assert salary["configured_max"] == 220_000.0
    assert salary["default_sensitivity"] == 185_000.0
    assert salary["forbidden"] is False


def test_schema_department_categories(client: TestClient):
    data = client.get("/v1/datasets/employees_demo/schema").json()
    dept = next(c for c in data["columns"] if c["name"] == "department")
    assert dept["type"] == "categorical"
    assert set(dept["categories"]) == {
        "Engineering", "Marketing", "HR", "Finance", "Design", "Legal"
    }


def test_schema_not_found(client: TestClient):
    r = client.get("/v1/datasets/nonexistent/schema")
    assert r.status_code == 404


# ─── 4. POST /v1/queries — sync execution ─────────────────────────────────────


_COUNT_QUERY = {
    "dataset_id": "employees_demo",
    "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
    "privacy": {"epsilon": 1.0},
}

_GROUP_BY_QUERY = {
    "dataset_id": "employees_demo",
    "query": {
        "sql": "SELECT department, COUNT(*) FROM employees GROUP BY department",
        "sensitivity_hints": {},
    },
    "privacy": {"epsilon": 1.0},
}

_AVG_SALARY_QUERY = {
    "dataset_id": "employees_demo",
    "query": {
        "sql": "SELECT AVG(salary) FROM employees",
        "sensitivity_hints": {"salary": {"min": 35000, "max": 220000}},
    },
    "privacy": {"epsilon": 1.0},
}


def test_sync_count_status(client: TestClient, demo_data):
    r = client.post("/v1/queries", json=_COUNT_QUERY)
    assert r.status_code == 200


def test_sync_count_envelope_fields(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_COUNT_QUERY).json()
    assert "query_id" in data
    assert data["status"] == "completed"
    assert data["simulated"] is False
    assert "privacy_accounting" in data
    assert "budget" in data
    assert "result" in data
    assert data["attack_flags"] == []


def test_sync_count_result_structure(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_COUNT_QUERY).json()
    result = data["result"]
    assert "rows" in result
    assert isinstance(result["rows"], list)
    assert result["total_rows"] >= 1
    assert "noise_metadata" in result


def test_sync_count_ungrouped_row(client: TestClient, demo_data):
    """COUNT(*) without GROUP BY returns one row with empty group_key."""
    data = client.post("/v1/queries", json=_COUNT_QUERY).json()
    rows = data["result"]["rows"]
    assert len(rows) == 1
    assert rows[0]["group_key"] == {}
    assert rows[0]["suppressed"] is False


def test_sync_group_by_department_row_count(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_GROUP_BY_QUERY).json()
    assert data["status"] == "completed"
    assert len(data["result"]["rows"]) == 2


def test_sync_group_by_has_group_keys(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_GROUP_BY_QUERY).json()
    for row in data["result"]["rows"]:
        assert "department" in row["group_key"]


# ─── Suppression: deterministic at the *pipeline* level ──────────────────────
#
# The previous version of these two tests was flaky: production suppression
# adds Laplace(0, 1/ε_test) noise (scale ≈ 2.0) to a group's true count and
# compares the noisy value to ``min_group_size``. With Legal at true_count=2
# and min_group_size=5, the noisy count exceeds the threshold whenever the
# Laplace draw is ≥ 3, which has probability ≈ 0.5·exp(-1.5) ≈ 11 %. The
# integration tests below assert "Legal IS suppressed" / "exactly one row
# was suppressed", so they failed on that ~11 % of runs.
#
# Fix: use the TEST-ONLY ``set_test_rng_seed`` hook on the DP pipeline. The
# seam is module-private and cleared by the autouse conftest fixture, so it
# cannot leak into production noise. The probabilistic *intent* (the Laplace
# threshold really behaves like a noisy threshold — sometimes-suppress on
# the boundary, almost-always-suppress for a true zero count, never for a
# huge count) is covered as mechanism-unit tests on ``should_suppress`` in
# tests/test_mechanisms.py (see ``test_suppress_*`` there). Splitting the
# concerns this way matches the brief: probabilistic at the mechanism-unit
# level, deterministic at the pipeline level with controlled noise.
@pytest.fixture
def _seeded_dp_noise():
    """Pin the per-query RNG so the suppression decision is reproducible.

    Seed 0 was chosen empirically: under Laplace(0, 2) it yields a draw
    well below 3 for the Legal group regardless of which DuckDB GROUP BY
    ordering the executor picks, so 2 + noise < 5 (suppressed) and
    200 + noise ≫ 5 (kept) both hold. Any seed in 0..5 also works; 0 was
    chosen as the smallest, least-surprising value.
    """
    dp_pipeline.set_test_rng_seed(0)
    yield
    dp_pipeline.set_test_rng_seed(None)


def test_sync_suppression_small_group(
    client: TestClient, demo_data, _seeded_dp_noise
):
    """Legal (2 rows) < min_group_size=5 → suppressed (deterministic noise)."""
    data = client.post("/v1/queries", json=_GROUP_BY_QUERY).json()
    rows = data["result"]["rows"]
    legal = next(
        (r for r in rows if r["group_key"].get("department") == "Legal"), None
    )
    assert legal is not None
    assert legal["suppressed"] is True
    assert legal["suppression_reason"] in ("low_count", "policy")


def test_sync_suppressed_row_count_correct(
    client: TestClient, demo_data, _seeded_dp_noise
):
    """suppressed_row_count == 1 once Legal is deterministically suppressed."""
    data = client.post("/v1/queries", json=_GROUP_BY_QUERY).json()
    assert data["result"]["suppressed_row_count"] == 1


def test_sync_non_suppressed_has_value(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_GROUP_BY_QUERY).json()
    rows = data["result"]["rows"]
    eng = next(r for r in rows if r["group_key"].get("department") == "Engineering")
    assert eng["suppressed"] is False
    assert eng["values"].get("count") is not None


def test_sync_avg_salary_status(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_AVG_SALARY_QUERY).json()
    assert data["status"] == "completed"
    assert len(data["result"]["rows"]) == 1


def test_sync_privacy_accounting_fields(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_COUNT_QUERY).json()
    acct = data["privacy_accounting"]
    assert acct["requested_epsilon"] == 1.0
    assert acct["epsilon_spent"] > 0
    assert acct["mechanism_used"] == "laplace"
    assert acct["composition_method"] == "sequential"


def test_sync_budget_decremented_after_query(client: TestClient, demo_data):
    before = client.get("/v1/budget").json()["budget"]["global"]["remaining"]
    client.post("/v1/queries", json=_COUNT_QUERY)
    after = client.get("/v1/budget").json()["budget"]["global"]["remaining"]
    assert after < before


def test_sync_query_recorded_in_audit(client: TestClient, demo_data):
    resp = client.post("/v1/queries", json=_COUNT_QUERY).json()
    query_id = resp["query_id"]
    audit = client.get("/v1/audit").json()
    ids = [e["query_id"] for e in audit["entries"]]
    assert query_id in ids


def test_sync_noise_metadata_present(client: TestClient, demo_data):
    data = client.post("/v1/queries", json=_COUNT_QUERY).json()
    nm = data["result"]["noise_metadata"]
    assert "mechanism" in nm
    assert "columns" in nm
    assert len(nm["columns"]) >= 1


# ─── 5. POST /v1/queries — budget exhaustion ──────────────────────────────────


def _exhaust_budget(client: TestClient) -> int:
    """Submit queries until 402; return number of successful queries.

    Each iteration uses a unique raw ε in (0.5, 1.0] so the Phase 3i query
    cache fingerprint differs per call — identical fingerprints would dedup
    to the first charge and the budget would never drain. All values snap
    up to the effective_epsilon=1.0 bin, so each success deducts 1.0.
    """
    count = 0
    for i in range(15):
        r = client.post("/v1/queries", json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0 - i * 0.01},
        })
        if r.status_code == 402:
            return count
        count += 1
    return count


def test_budget_exhaustion_returns_402(client: TestClient, demo_data):
    _exhaust_budget(client)
    # Use ε=0.55 (fresh fingerprint, still snaps to bin 1.0) so this isn't
    # a cache hit on one of the _exhaust_budget iterations.
    r = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 0.55},
    })
    assert r.status_code == 402


def test_budget_exhaustion_detail_message(client: TestClient, demo_data):
    _exhaust_budget(client)
    r = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 0.56},
    })
    assert r.status_code == 402
    # Normalized error envelope (Phase 3-stab) uses "message", not "detail".
    body = r.json()
    assert body["error"] == "BUDGET_EXHAUSTED"
    assert "message" in body


def test_budget_exhausted_flag_true(client: TestClient, demo_data):
    _exhaust_budget(client)
    snap = client.get("/v1/budget").json()["budget"]
    assert snap["budget_exhausted"] is True


# ─── 6. POST /v1/queries — validation errors ──────────────────────────────────


def test_query_invalid_sql(client: TestClient, demo_data):
    r = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "NOT VALID SQL !!!@#$", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
    })
    assert r.status_code in (400, 422)


def test_query_unknown_dataset(client: TestClient):
    r = client.post("/v1/queries", json={
        "dataset_id": "nonexistent_dataset",
        "query": {"sql": "SELECT COUNT(*) FROM t", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
    })
    assert r.status_code in (400, 404, 422)


def test_query_missing_epsilon(client: TestClient):
    r = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {},
    })
    assert r.status_code == 422


# ─── 7. POST /v1/queries — async path ────────────────────────────────────────


def test_async_query_returns_pending(client: TestClient, demo_data):
    r = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
        "options": {"async": True},
    })
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "pending"
    assert data["result"] is None
    assert "query_id" in data


def test_async_pending_envelope_stored(client: TestClient, demo_data):
    """Pending envelope is immediately retrievable by GET /v1/queries/{id}."""
    r = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
        "options": {"async": True},
    })
    query_id = r.json()["query_id"]
    stored = client.get(f"/v1/queries/{query_id}")
    assert stored.status_code == 200
    assert stored.json()["query_id"] == query_id


# ─── 8. POST /v1/queries/simulate ────────────────────────────────────────────


def test_simulate_status(client: TestClient, demo_data):
    r = client.post("/v1/queries/simulate", json=_COUNT_QUERY)
    assert r.status_code == 200


def test_simulate_marked_simulated(client: TestClient, demo_data):
    data = client.post("/v1/queries/simulate", json=_COUNT_QUERY).json()
    assert data["simulated"] is True
    assert data["simulation"] is not None


def test_simulate_no_audit_entry(client: TestClient, demo_data):
    """Simulation must not record to the audit log."""
    client.post("/v1/queries/simulate", json=_COUNT_QUERY)
    assert client.get("/v1/audit").json()["total"] == 0


def test_simulate_cache_hit_free(client: TestClient, demo_data):
    """Identical simulation request returns cached result (cost=0)."""
    client.post("/v1/queries/simulate", json=_COUNT_QUERY)
    r2 = client.post("/v1/queries/simulate", json=_COUNT_QUERY)
    data = r2.json()
    assert data["cached"] is True
    assert data["simulation"]["from_simulation_cache"] is True
    assert data["simulation"]["epsilon_cost_preview"] == 0.0


def test_simulate_group_by_rows(client: TestClient, demo_data):
    data = client.post("/v1/queries/simulate", json=_GROUP_BY_QUERY).json()
    assert len(data["result"]["rows"]) == 2


def test_simulate_async_rejected(client: TestClient):
    r = client.post("/v1/queries/simulate", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
        "options": {"async": True},
    })
    assert r.status_code == 400


# ─── 9. GET /v1/budget ────────────────────────────────────────────────────────


def test_budget_status(client: TestClient):
    r = client.get("/v1/budget")
    assert r.status_code == 200


def test_budget_structure(client: TestClient):
    data = client.get("/v1/budget").json()
    assert "budget" in data
    b = data["budget"]
    assert "global" in b
    assert "datasets" in b
    assert "budget_exhausted" in b


def test_budget_global_total(client: TestClient):
    g = client.get("/v1/budget").json()["budget"]["global"]
    assert g["total"] == 10.0
    assert g["remaining"] == 10.0
    assert g["consumed"] == 0.0


def test_budget_not_exhausted_initially(client: TestClient):
    data = client.get("/v1/budget").json()["budget"]
    assert data["budget_exhausted"] is False


def test_budget_per_dataset(client: TestClient):
    data = client.get("/v1/budget").json()["budget"]
    assert len(data["datasets"]) >= 1
    ds = next(d for d in data["datasets"] if d["dataset_id"] == "employees_demo")
    assert ds["total"] == 10.0


# ─── 10. POST /v1/queries/preview-cohort ─────────────────────────────────────


def test_cohort_preview_status(client: TestClient, demo_data):
    r = client.post("/v1/queries/preview-cohort", json={
        "dataset_id": "employees_demo",
        "filters": [{"column": "department", "op": "eq", "value": "Engineering"}],
        "group_by": [],
    })
    assert r.status_code == 200


def test_cohort_preview_structure(client: TestClient, demo_data):
    data = client.post("/v1/queries/preview-cohort", json={
        "dataset_id": "employees_demo",
        "filters": [],
        "group_by": ["department"],
    }).json()
    assert "approximate_total_rows" in data
    assert "groups" in data
    assert "epsilon_spent" in data
    assert "budget_after" in data


def test_cohort_preview_group_keys(client: TestClient, demo_data):
    data = client.post("/v1/queries/preview-cohort", json={
        "dataset_id": "employees_demo",
        "filters": [],
        "group_by": ["department"],
    }).json()
    # Should have groups for each department in test data
    assert len(data["groups"]) >= 1
    for g in data["groups"]:
        assert "department" in g["group_key"]
        assert "approximate_count" in g


def test_cohort_preview_filter_reduces_count(client: TestClient, demo_data):
    """Cohort preview charges a fixed ε=0.1 → Laplace noise scale 10. Against
    a 202-row fixture the full vs Engineering (200-row) comparison is within
    noise, so we filter for a department that has NO rows. True counts are
    202 vs 0 → either the 0-row group is suppressed (approximate_count=0)
    or its noisy count is O(noise_scale). Either way it's far below the
    ~200 expected on the unfiltered side, so the inequality holds without
    tolerance tuning."""
    full = client.post("/v1/queries/preview-cohort", json={
        "dataset_id": "employees_demo",
        "filters": [],
        "group_by": [],
    }).json()
    empty = client.post("/v1/queries/preview-cohort", json={
        "dataset_id": "employees_demo",
        "filters": [
            {"column": "department", "op": "eq", "value": "NonexistentDept"}
        ],
        "group_by": [],
    }).json()
    assert empty["approximate_total_rows"] <= full["approximate_total_rows"]


# ─── 11. GET /v1/audit ────────────────────────────────────────────────────────


def test_audit_empty_initially(client: TestClient):
    data = client.get("/v1/audit").json()
    assert data["entries"] == []
    assert data["total"] == 0


def test_audit_populated_after_query(client: TestClient, demo_data):
    client.post("/v1/queries", json=_COUNT_QUERY)
    data = client.get("/v1/audit").json()
    assert data["total"] == 1
    entry = data["entries"][0]
    assert entry["dataset_id"] == "employees_demo"
    assert entry["epsilon_spent"] > 0
    assert "query_id" in entry
    assert "timestamp" in entry


def test_audit_newest_first(client: TestClient, demo_data):
    client.post("/v1/queries", json=_COUNT_QUERY)
    client.post("/v1/queries", json=_COUNT_QUERY)
    data = client.get("/v1/audit").json()
    assert data["total"] == 2
    assert data["entries"][0]["timestamp"] >= data["entries"][1]["timestamp"]


def test_audit_limit_param(client: TestClient, demo_data):
    for _ in range(5):
        client.post("/v1/queries", json=_COUNT_QUERY)
    data = client.get("/v1/audit?limit=3").json()
    assert len(data["entries"]) == 3
    assert data["next_cursor"] is not None


def test_audit_cursor_pagination(client: TestClient, demo_data):
    for _ in range(5):
        client.post("/v1/queries", json=_COUNT_QUERY)
    r1 = client.get("/v1/audit?limit=3").json()
    r2 = client.get(f"/v1/audit?limit=3&cursor={r1['next_cursor']}").json()
    assert len(r2["entries"]) == 2
    assert r2["next_cursor"] is None


# ─── 12. GET /v1/queries/{id} ─────────────────────────────────────────────────


def test_get_query_not_found(client: TestClient):
    r = client.get("/v1/queries/no-such-id")
    assert r.status_code == 404


def test_get_query_completed(client: TestClient, demo_data):
    resp = client.post("/v1/queries", json=_COUNT_QUERY).json()
    query_id = resp["query_id"]
    r = client.get(f"/v1/queries/{query_id}")
    assert r.status_code == 200
    data = r.json()
    assert data["query_id"] == query_id
    assert data["status"] == "completed"
    assert data["result"] is not None


# ─── 13. Attack detection ─────────────────────────────────────────────────────


def test_differencing_flag_triggered(client: TestClient, demo_data):
    """Q1 (no WHERE) → Q2 (with WHERE subgroup) must raise differencing flag."""
    client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
    })
    r2 = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {
            "sql": "SELECT COUNT(*) FROM employees WHERE department = 'Engineering'",
            "sensitivity_hints": {},
        },
        "privacy": {"epsilon": 1.0},
    })
    flags = r2.json().get("attack_flags", [])
    diff_flags = [f for f in flags if f["type"] == "differencing"]
    assert len(diff_flags) == 1
    assert diff_flags[0]["severity"] == "warning"


def test_attack_flags_in_audit(client: TestClient, demo_data):
    """Differencing flag must appear in the audit entry."""
    client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
    })
    client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {
            "sql": "SELECT COUNT(*) FROM employees WHERE department = 'Engineering'",
            "sensitivity_hints": {},
        },
        "privacy": {"epsilon": 1.0},
    })
    audit = client.get("/v1/audit").json()
    flagged = [e for e in audit["entries"] if e["attack_flags"]]
    assert len(flagged) >= 1
    assert flagged[0]["attack_flags"][0]["type"] == "differencing"


def test_no_flag_for_all_grouped_queries(client: TestClient, demo_data):
    """Two queries both with WHERE should NOT trigger differencing."""
    client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {
            "sql": "SELECT COUNT(*) FROM employees WHERE department = 'Engineering'",
            "sensitivity_hints": {},
        },
        "privacy": {"epsilon": 1.0},
    })
    r2 = client.post("/v1/queries", json={
        "dataset_id": "employees_demo",
        "query": {
            "sql": "SELECT COUNT(*) FROM employees WHERE department = 'Legal'",
            "sensitivity_hints": {},
        },
        "privacy": {"epsilon": 1.0},
    })
    flags = r2.json().get("attack_flags", [])
    diff_flags = [f for f in flags if f["type"] == "differencing"]
    assert diff_flags == []
