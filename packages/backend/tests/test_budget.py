"""
Integration tests for Part 4: Privacy Budget Management.

All tests use a module-scoped DuckDB fixture (same parquet setup as
test_queries.py) and a function-scoped budget reset so each test starts
with a clean ledger.

Tests cover:
  - budget reservation and commit path
  - budget exhaustion → HTTP 402
  - rollback releases reserved epsilon
  - no stale reservations after success or failure
  - GET /v1/budget accurate snapshot
  - simulate endpoint: fresh execution and cache deduplication
  - cohort preview endpoint charges epsilon
  - concurrent queries within budget
"""
import pathlib
import tempfile
import threading

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.core.budget.ledger import (
    commit,
    get_snapshot,
    reserve,
    reset_for_testing,
    rollback,
    BudgetExhaustedError,
)
from app.core.duckdb_conn import register_parquet_view


# ─── Fixtures ─────────────────────────────────────────────────────────────────

_TENANT = "default"
_USER = "anonymous"


@pytest.fixture(scope="module")
def budget_demo_data(client: TestClient) -> None:  # type: ignore[return]
    """Register employees DuckDB view for budget tests."""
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
        path = pathlib.Path(tmpdir) / "employees_budget.parquet"
        df.to_parquet(path, index=False)
        register_parquet_view("employees", path)
        yield


@pytest.fixture(autouse=True)
def fresh_budget() -> None:  # type: ignore[return]
    """Reset in-memory ledger and simulation cache before and after each test."""
    from app.api.queries import reset_sim_cache_for_testing
    reset_for_testing()
    reset_sim_cache_for_testing()
    yield
    reset_for_testing()
    reset_sim_cache_for_testing()


# ─── Helpers ──────────────────────────────────────────────────────────────────


def post_query(client: TestClient, sql: str = "SELECT COUNT(*) FROM employees", epsilon: float = 1.0) -> dict:
    return client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": sql, "sensitivity_hints": {}},
            "privacy": {"epsilon": epsilon},
        },
    ).json()


def post_simulate(client: TestClient, sql: str = "SELECT COUNT(*) FROM employees", epsilon: float = 1.0) -> dict:
    return client.post(
        "/v1/queries/simulate",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": sql, "sensitivity_hints": {}},
            "privacy": {"epsilon": epsilon},
        },
    ).json()


# ─── Ledger unit tests (no HTTP) ──────────────────────────────────────────────


def test_reserve_decrements_remaining(client: TestClient) -> None:
    snap_before = get_snapshot(_TENANT, _USER)
    remaining_before = snap_before["global"]["remaining"]

    reserve(_TENANT, _USER, "employees_demo", "qid-1", 1.0)

    snap_after = get_snapshot(_TENANT, _USER)
    # reserved increased, remaining decreased
    assert snap_after["global"]["reserved"] == pytest.approx(1.0)
    assert snap_after["global"]["remaining"] == pytest.approx(remaining_before - 1.0)


def test_commit_moves_reserved_to_consumed(client: TestClient) -> None:
    reserve(_TENANT, _USER, "employees_demo", "qid-2", 2.0)
    commit("qid-2", 2.0)

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["reserved"] == pytest.approx(0.0)
    assert snap["global"]["consumed"] == pytest.approx(2.0)


def test_rollback_releases_reserved(client: TestClient) -> None:
    snap_before = get_snapshot(_TENANT, _USER)
    remaining_before = snap_before["global"]["remaining"]

    reserve(_TENANT, _USER, "employees_demo", "qid-3", 1.5)
    rollback("qid-3")

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["reserved"] == pytest.approx(0.0)
    assert snap["global"]["consumed"] == pytest.approx(0.0)
    assert snap["global"]["remaining"] == pytest.approx(remaining_before)


def test_reserve_raises_when_exhausted(client: TestClient) -> None:
    # Drain the budget completely
    reserve(_TENANT, _USER, "employees_demo", "qid-drain", 10.0)
    commit("qid-drain", 10.0)

    with pytest.raises(BudgetExhaustedError):
        reserve(_TENANT, _USER, "employees_demo", "qid-over", 0.1)


def test_commit_is_idempotent(client: TestClient) -> None:
    """Calling commit twice does not double-count consumed."""
    reserve(_TENANT, _USER, "employees_demo", "qid-idem", 1.0)
    commit("qid-idem", 1.0)
    commit("qid-idem", 1.0)  # second call is a no-op

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["consumed"] == pytest.approx(1.0)


def test_rollback_is_idempotent(client: TestClient) -> None:
    reserve(_TENANT, _USER, "employees_demo", "qid-rb", 1.0)
    rollback("qid-rb")
    rollback("qid-rb")  # second call is a no-op

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["reserved"] == pytest.approx(0.0)
    assert snap["global"]["consumed"] == pytest.approx(0.0)


def test_no_stale_reservation_after_commit(client: TestClient) -> None:
    reserve(_TENANT, _USER, "employees_demo", "qid-stale1", 3.0)
    commit("qid-stale1", 3.0)

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["reserved"] == pytest.approx(0.0)


def test_no_stale_reservation_after_rollback(client: TestClient) -> None:
    reserve(_TENANT, _USER, "employees_demo", "qid-stale2", 3.0)
    rollback("qid-stale2")

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["reserved"] == pytest.approx(0.0)


# ─── HTTP query tests ─────────────────────────────────────────────────────────


def test_query_charges_budget(client: TestClient, budget_demo_data: None) -> None:
    """A successful query reduces remaining budget by effective_epsilon."""
    snap_before = get_snapshot(_TENANT, _USER)
    remaining_before = snap_before["global"]["remaining"]

    data = post_query(client, epsilon=1.0)
    assert data["status"] == "completed"

    snap_after = get_snapshot(_TENANT, _USER)
    # effective_epsilon for 1.0 is 1.0 (exact bin)
    assert snap_after["global"]["remaining"] == pytest.approx(remaining_before - 1.0)
    assert snap_after["global"]["consumed"] == pytest.approx(1.0)
    assert snap_after["global"]["reserved"] == pytest.approx(0.0)


def test_query_budget_in_response(client: TestClient, budget_demo_data: None) -> None:
    """Budget snapshot in query response shows post-commit state."""
    data = post_query(client, epsilon=1.0)
    budget = data["budget"]
    g = budget["global"]

    assert g["total"] == pytest.approx(10.0)
    assert g["consumed"] == pytest.approx(1.0)
    assert g["reserved"] == pytest.approx(0.0)
    assert g["remaining"] == pytest.approx(9.0)
    assert budget["budget_exhausted"] is False


def test_budget_exhausted_returns_402(client: TestClient, budget_demo_data: None) -> None:
    """When budget is exhausted, subsequent queries return HTTP 402."""
    # Consume full budget (effective_epsilon for 10.0 is 10.0, the max bin)
    r1 = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 10.0},
        },
    )
    assert r1.status_code == 200

    # Budget now at 0; next query must be rejected.
    # epsilon=1.0 is the smallest valid bin (must exceed EPSILON_TEST=0.5).
    r2 = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0},
        },
    )
    assert r2.status_code == 402


def test_no_reservation_left_after_successful_query(client: TestClient, budget_demo_data: None) -> None:
    """After a successful query, reserved must be 0."""
    post_query(client, epsilon=1.0)

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["reserved"] == pytest.approx(0.0)


# ─── GET /v1/budget ───────────────────────────────────────────────────────────


def test_budget_endpoint_status(client: TestClient) -> None:
    r = client.get("/v1/budget")
    assert r.status_code == 200


def test_budget_endpoint_structure(client: TestClient) -> None:
    data = client.get("/v1/budget").json()
    assert "budget" in data
    assert "global" in data["budget"]
    assert "datasets" in data["budget"]
    assert isinstance(data["budget"]["datasets"], list)
    assert "user_id" in data
    assert "composition_method" in data
    assert "total_query_count" in data


def test_budget_endpoint_initial_values(client: TestClient) -> None:
    """Fresh budget: consumed=0, remaining=total."""
    data = client.get("/v1/budget").json()
    g = data["budget"]["global"]
    assert g["consumed"] == pytest.approx(0.0)
    assert g["remaining"] == pytest.approx(g["total"])
    assert g["reserved"] == pytest.approx(0.0)
    assert data["budget"]["budget_exhausted"] is False


def test_budget_endpoint_reflects_queries(client: TestClient, budget_demo_data: None) -> None:
    """GET /v1/budget shows consumed epsilon after queries."""
    post_query(client, epsilon=1.0)
    post_query(client, epsilon=2.0)  # snaps to 2.0 bin → effective 2.0

    data = client.get("/v1/budget").json()
    g = data["budget"]["global"]
    # 1.0 + 2.0 = 3.0 consumed
    assert g["consumed"] == pytest.approx(3.0)
    assert data["total_query_count"] == 2


def test_budget_endpoint_not_stub(client: TestClient) -> None:
    r = client.get("/v1/budget")
    assert r.status_code != 501


# ─── Simulate endpoint ────────────────────────────────────────────────────────


def test_simulate_returns_200(client: TestClient, budget_demo_data: None) -> None:
    r = client.post(
        "/v1/queries/simulate",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0},
        },
    )
    assert r.status_code == 200


def test_simulate_flag_set(client: TestClient, budget_demo_data: None) -> None:
    data = post_simulate(client)
    assert data["simulated"] is True


def test_simulate_does_not_charge_budget(client: TestClient, budget_demo_data: None) -> None:
    """Simulate is a free preview — the pipeline runs with simulated=True and
    the ledger is never touched. A repeat of an identical query would be cache-
    served anyway, so the semantic guarantee is: a simulate call never
    mutates the ε-ledger."""
    snap_before = get_snapshot(_TENANT, _USER)
    post_simulate(client, epsilon=1.0)
    snap_after = get_snapshot(_TENANT, _USER)

    assert snap_after["global"]["consumed"] == pytest.approx(snap_before["global"]["consumed"])
    assert snap_after["global"]["reserved"] == pytest.approx(0.0)


def test_simulate_cache_deduplication(client: TestClient, budget_demo_data: None) -> None:
    """Second identical simulate call returns cache hit, does not re-charge budget."""
    post_simulate(client, epsilon=1.0)
    snap1 = get_snapshot(_TENANT, _USER)
    consumed_after_first = snap1["global"]["consumed"]

    data2 = post_simulate(client, epsilon=1.0)
    snap2 = get_snapshot(_TENANT, _USER)

    # Budget must not increase
    assert snap2["global"]["consumed"] == pytest.approx(consumed_after_first)
    assert data2["simulation"]["from_simulation_cache"] is True
    assert data2["simulation"]["epsilon_cost_preview"] == pytest.approx(0.0)


def test_simulate_different_epsilon_not_cached(client: TestClient, budget_demo_data: None) -> None:
    """Different epsilon → different simulation cache key.

    Both calls go through the pipeline fresh (from_simulation_cache=False).
    Neither charges the budget — simulate is free — so the test checks the
    cache-miss signal rather than a budget delta.
    """
    data1 = post_simulate(client, epsilon=1.0)
    data2 = post_simulate(client, epsilon=2.0)

    assert data1["simulation"]["from_simulation_cache"] is False
    assert data2["simulation"]["from_simulation_cache"] is False

    # Neither side effects the ledger.
    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["consumed"] == pytest.approx(0.0)


def test_simulate_on_exhausted_budget_still_returns_200(
    client: TestClient, budget_demo_data: None
) -> None:
    """Simulate is independent of the live ε-ledger: it surfaces the current
    snapshot but never reserves, so it continues to work as a preview even
    when the real-query path would 402. The budget snapshot embedded in the
    response must reflect the exhausted state so the caller can react."""
    # Drain the ledger via the real pipeline.
    reserve(_TENANT, _USER, "employees_demo", "drain", 10.0)
    commit("drain", 10.0)

    r = client.post(
        "/v1/queries/simulate",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT AVG(salary) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0},
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["simulated"] is True
    assert data["budget"]["global"]["remaining"] == pytest.approx(0.0)
    assert data["budget"]["budget_exhausted"] is True


# ─── Cohort preview ───────────────────────────────────────────────────────────


def test_cohort_preview_returns_200(client: TestClient, budget_demo_data: None) -> None:
    r = client.post(
        "/v1/queries/preview-cohort",
        json={
            "dataset_id": "employees_demo",
            "filters": [],
            "group_by": ["department"],
        },
    )
    assert r.status_code == 200


def test_cohort_preview_structure(client: TestClient, budget_demo_data: None) -> None:
    data = client.post(
        "/v1/queries/preview-cohort",
        json={
            "dataset_id": "employees_demo",
            "filters": [],
            "group_by": ["department"],
        },
    ).json()

    assert "approximate_total_rows" in data
    assert "groups" in data
    assert isinstance(data["groups"], list)
    assert "epsilon_spent" in data
    assert "budget_after" in data


def test_cohort_preview_charges_epsilon(client: TestClient, budget_demo_data: None) -> None:
    """Cohort preview charges 0.1 epsilon from the dataset budget."""
    snap_before = get_snapshot(_TENANT, _USER)
    remaining_before = snap_before["global"]["remaining"]

    client.post(
        "/v1/queries/preview-cohort",
        json={
            "dataset_id": "employees_demo",
            "filters": [],
            "group_by": [],
        },
    )

    snap_after = get_snapshot(_TENANT, _USER)
    assert snap_after["global"]["consumed"] == pytest.approx(0.1)
    assert snap_after["global"]["remaining"] == pytest.approx(remaining_before - 0.1)


def test_cohort_preview_exhausted_returns_402(client: TestClient, budget_demo_data: None) -> None:
    """Cohort preview on exhausted budget returns 402."""
    # Drain budget
    reserve(_TENANT, _USER, "employees_demo", "drain", 10.0)
    commit("drain", 10.0)

    r = client.post(
        "/v1/queries/preview-cohort",
        json={
            "dataset_id": "employees_demo",
            "filters": [],
            "group_by": [],
        },
    )
    assert r.status_code == 402


def test_cohort_preview_unknown_dataset(client: TestClient) -> None:
    r = client.post(
        "/v1/queries/preview-cohort",
        json={
            "dataset_id": "nonexistent",
            "filters": [],
            "group_by": [],
        },
    )
    assert r.status_code == 400


def test_cohort_preview_with_filter(client: TestClient, budget_demo_data: None) -> None:
    """Filter by department = Engineering."""
    data = client.post(
        "/v1/queries/preview-cohort",
        json={
            "dataset_id": "employees_demo",
            "filters": [{"column": "department", "op": "eq", "value": "Engineering"}],
            "group_by": [],
        },
    ).json()

    assert "approximate_total_rows" in data
    assert data["epsilon_spent"] == pytest.approx(0.1)


def test_cohort_preview_epsilon_in_response(client: TestClient, budget_demo_data: None) -> None:
    data = client.post(
        "/v1/queries/preview-cohort",
        json={
            "dataset_id": "employees_demo",
            "filters": [],
            "group_by": [],
        },
    ).json()
    assert data["epsilon_spent"] == pytest.approx(0.1)


# ─── Concurrency ──────────────────────────────────────────────────────────────


def test_concurrent_queries_do_not_double_spend(client: TestClient, budget_demo_data: None) -> None:
    """Multiple concurrent queries must not spend more than the available budget."""
    errors: list[Exception] = []
    results: list[int] = []  # HTTP status codes

    def run_query() -> None:
        try:
            r = client.post(
                "/v1/queries",
                json={
                    "dataset_id": "employees_demo",
                    "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
                    "privacy": {"epsilon": 1.0},
                },
            )
            results.append(r.status_code)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=run_query) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Unexpected exceptions: {errors}"

    snap = get_snapshot(_TENANT, _USER)
    # consumed must not exceed total_budget (10.0)
    assert snap["global"]["consumed"] <= snap["global"]["total"] + 1e-6
    assert snap["global"]["reserved"] == pytest.approx(0.0)

    # All results must be 200 (budget is 10.0, 5 queries × 1.0 = 5.0 ≤ 10.0)
    assert all(s == 200 for s in results), f"Some queries failed: {results}"


def test_concurrent_queries_reject_on_exhaustion(client: TestClient, budget_demo_data: None) -> None:
    """12 concurrent queries → 10 succeed, 2 return 402.

    Each thread uses a distinct raw ε in (0.5, 1.0] so every request has
    a unique Phase 3i query-cache fingerprint (otherwise the cache would
    dedup identical requests to one charge). All values snap up to bin
    1.0, so the real reservation/commit is 1.0 per success.
    """
    results: list[int] = []
    lock = threading.Lock()

    def run_query(i: int) -> None:
        r = client.post(
            "/v1/queries",
            json={
                "dataset_id": "employees_demo",
                "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
                "privacy": {"epsilon": 1.0 - i * 0.01},
            },
        )
        with lock:
            results.append(r.status_code)

    threads = [threading.Thread(target=run_query, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    ok = results.count(200)
    rejected = results.count(402)
    assert ok == 10, f"Expected 10 successes, got {ok}: {results}"
    assert rejected == 2, f"Expected 2 rejections, got {rejected}: {results}"

    snap = get_snapshot(_TENANT, _USER)
    assert snap["global"]["consumed"] == pytest.approx(10.0)
    assert snap["global"]["reserved"] == pytest.approx(0.0)
    assert snap["budget_exhausted"] is True
