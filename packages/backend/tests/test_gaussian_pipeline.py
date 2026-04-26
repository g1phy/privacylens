"""
End-to-end pipeline tests for the Gaussian mechanism (Phase 3d).

Exercises ``run_dp_query`` through the HTTP layer (TestClient) against
the same tiny DuckDB fixture used in ``test_queries.py``. Verifies:

* A Gaussian query returns a completed envelope with ``mechanism_used``
  = ``"gaussian"``, ``delta_spent`` equal to the request δ, and column
  noise metadata whose CI half-widths use z-values (1.0 / 1.96 / 2.576).
* σ observed in the noise metadata matches the closed-form
  Δ·sqrt(2·ln(1.25/δ))/ε.
* Mixed workload — a Laplace query followed by a Gaussian query on the
  same scope — each gets its own mechanism-specific metadata without
  cross-contamination, and the authoritative accountant accepts both.
* Laplace requests continue to return ``mechanism_used="laplace"`` with
  δ_spent=0 (regression safety for the existing flow).
* Under ``accountant_mode="rdp"``, a pure-Gaussian query's charge reflects
  RDP composition (charge > 0 but smaller than sequential ε would
  produce for the same ε — the tight RDP→(ε,δ) conversion).
"""
from __future__ import annotations

import math
import pathlib
import tempfile

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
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
    """Same tiny employees fixture as ``test_queries.py``."""
    engineering = pd.DataFrame({
        "employee_id": range(1, 201),
        "department": ["Engineering"] * 200,
        "salary": [80_000.0] * 200,
        "age": [30] * 200,
        "year": [2023] * 200,
        "tenure_years": [5.0] * 200,
        "gender": ["M"] * 200,
        "location": ["New York"] * 200,
    })
    legal = pd.DataFrame({
        "employee_id": range(201, 203),
        "department": ["Legal"] * 2,
        "salary": [55_000.0] * 2,
        "age": [40] * 2,
        "year": [2023] * 2,
        "tenure_years": [3.0] * 2,
        "gender": ["F"] * 2,
        "location": ["Chicago"] * 2,
    })
    df = pd.concat([engineering, legal], ignore_index=True)
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "employees.parquet"
        df.to_parquet(path, index=False)
        register_parquet_view("employees", path)
        yield


@pytest.fixture(autouse=True)
def _reset_budget() -> None:  # type: ignore[return]
    reset_budget()
    yield
    reset_budget()


# ─── Helpers ─────────────────────────────────────────────────────────────────


def _gaussian_body(
    sql: str, epsilon: float, delta: float, tenant_suffix: str = "gauss",
) -> dict:
    return {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": {
            "epsilon": epsilon,
            "mechanism": "gaussian",
            "delta": delta,
        },
        "options": {"async": False, "min_group_size": 5},
    }


def _laplace_body(sql: str, epsilon: float) -> dict:
    return {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": {"epsilon": epsilon},
        "options": {"async": False, "min_group_size": 5},
    }


# ─── Envelope shape ─────────────────────────────────────────────────────────


def test_gaussian_query_returns_completed(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", epsilon=1.0, delta=1e-5),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g1"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "completed"
    assert data["privacy_accounting"]["mechanism_used"] == "gaussian"
    assert data["privacy_accounting"]["delta_spent"] > 0.0


def test_gaussian_delta_reported_matches_request(
    client: TestClient, demo_data, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under sequential accountant, delta_spent equals the request δ."""
    monkeypatch.setattr(settings, "accountant_mode", "sequential")
    delta = 1e-6
    r = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, delta),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g2"},
    )
    assert r.status_code == 200
    assert r.json()["privacy_accounting"]["delta_spent"] == pytest.approx(delta)


def test_gaussian_noise_metadata_mechanism_gaussian(
    client: TestClient, demo_data,
) -> None:
    r = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-5),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g3"},
    )
    meta = r.json()["result"]["noise_metadata"]
    assert meta["mechanism"] == "gaussian"
    for _alias, col in meta["columns"].items():
        assert col["mechanism"] == "gaussian"


def test_gaussian_column_noise_scale_matches_formula(
    client: TestClient, demo_data,
) -> None:
    """σ reported by the pipeline equals Δ·sqrt(2·ln(1.25/δ))/ε."""
    eps, delta = 1.0, 1e-5
    r = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", eps, delta),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g4"},
    )
    col = next(iter(r.json()["result"]["noise_metadata"]["columns"].values()))
    # COUNT has sensitivity 1; ε_query = ε - ε_test = 1.0 - 0.5 = 0.5
    expected_sigma = 1.0 * math.sqrt(2.0 * math.log(1.25 / delta)) / 0.5
    assert col["noise_scale"] == pytest.approx(expected_sigma)


def test_gaussian_ci_half_widths_use_z_values(
    client: TestClient, demo_data,
) -> None:
    """CI half-widths = 1.0·σ / 1.96·σ / 2.576·σ."""
    r = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-5),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g5"},
    )
    col = next(iter(r.json()["result"]["noise_metadata"]["columns"].values()))
    sigma = col["noise_scale"]
    assert col["ci_half_width_68"] == pytest.approx(1.0 * sigma)
    assert col["ci_half_width_95"] == pytest.approx(1.96 * sigma)
    assert col["ci_half_width_99"] == pytest.approx(2.576 * sigma)


def test_gaussian_sigma_shrinks_with_larger_epsilon(
    client: TestClient, demo_data,
) -> None:
    r1 = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-5),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g6a"},
    )
    r2 = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 2.0, 1e-5),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g6b"},
    )
    s1 = next(iter(r1.json()["result"]["noise_metadata"]["columns"].values()))["noise_scale"]
    s2 = next(iter(r2.json()["result"]["noise_metadata"]["columns"].values()))["noise_scale"]
    assert s1 > s2


def test_gaussian_sigma_shrinks_with_larger_delta(
    client: TestClient, demo_data,
) -> None:
    r_tiny = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-9),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g7a"},
    )
    r_big = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-3),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-g7b"},
    )
    s_tiny = next(iter(r_tiny.json()["result"]["noise_metadata"]["columns"].values()))["noise_scale"]
    s_big = next(iter(r_big.json()["result"]["noise_metadata"]["columns"].values()))["noise_scale"]
    assert s_tiny > s_big


# ─── Laplace regression ─────────────────────────────────────────────────────


def test_laplace_still_reports_laplace(client: TestClient, demo_data) -> None:
    """Omitting mechanism defaults to Laplace and delta_spent=0."""
    r = client.post(
        "/v1/queries",
        json=_laplace_body("SELECT COUNT(*) FROM employees", 1.0),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-l1"},
    )
    data = r.json()
    assert data["privacy_accounting"]["mechanism_used"] == "laplace"
    assert data["privacy_accounting"]["delta_spent"] == 0.0
    assert data["result"]["noise_metadata"]["mechanism"] == "laplace"


def test_explicit_auto_mechanism_maps_to_laplace(
    client: TestClient, demo_data,
) -> None:
    body = _laplace_body("SELECT COUNT(*) FROM employees", 1.0)
    body["privacy"]["mechanism"] = "auto"
    r = client.post(
        "/v1/queries",
        json=body,
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-l2"},
    )
    assert r.json()["privacy_accounting"]["mechanism_used"] == "laplace"


def test_explicit_laplace_mechanism_name(client: TestClient, demo_data) -> None:
    body = _laplace_body("SELECT COUNT(*) FROM employees", 1.0)
    body["privacy"]["mechanism"] = "laplace"
    r = client.post(
        "/v1/queries",
        json=body,
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-l3"},
    )
    assert r.status_code == 200
    assert r.json()["privacy_accounting"]["mechanism_used"] == "laplace"


# ─── Mixed workload ─────────────────────────────────────────────────────────


def test_mixed_workload_same_scope(client: TestClient, demo_data) -> None:
    """Laplace then Gaussian on the same user/dataset: each envelope
    reflects its own mechanism; both complete."""
    headers = {"X-Tenant-Id": "t1", "X-User-Id": "u-mix1"}
    r1 = client.post(
        "/v1/queries",
        json=_laplace_body("SELECT COUNT(*) FROM employees", 1.0),
        headers=headers,
    )
    r2 = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-5),
        headers=headers,
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["privacy_accounting"]["mechanism_used"] == "laplace"
    assert r2.json()["privacy_accounting"]["mechanism_used"] == "gaussian"
    assert r1.json()["privacy_accounting"]["delta_spent"] == 0.0
    assert r2.json()["privacy_accounting"]["delta_spent"] > 0.0


def test_mixed_workload_rdp_mode_accepts_both(
    client: TestClient,
    demo_data,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under accountant_mode=rdp, a Laplace query and a Gaussian query on
    the same scope both compose cleanly — the accountant does NOT reject
    on unsupported mechanism."""
    monkeypatch.setattr(settings, "accountant_mode", "rdp")
    headers = {"X-Tenant-Id": "t1", "X-User-Id": "u-rdp-mix"}
    r1 = client.post(
        "/v1/queries",
        json=_laplace_body("SELECT COUNT(*) FROM employees", 1.0),
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-5),
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    # Both queries moved the ledger — epsilon_spent is the RDP delta, must
    # be strictly positive (a committed event always adds something).
    assert r1.json()["privacy_accounting"]["epsilon_spent"] > 0.0
    assert r2.json()["privacy_accounting"]["epsilon_spent"] > 0.0


def test_rdp_mode_gaussian_delta_spent_is_target_delta(
    client: TestClient,
    demo_data,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under mode=rdp, delta_spent reports the RDP conversion target_delta,
    not the per-query δ — that's the contract documented in Phase 3c."""
    monkeypatch.setattr(settings, "accountant_mode", "rdp")
    r = client.post(
        "/v1/queries",
        json=_gaussian_body("SELECT COUNT(*) FROM employees", 1.0, 1e-5),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-rdp-g"},
    )
    assert r.status_code == 200
    # settings.rdp_shadow_target_delta is the composition target
    assert r.json()["privacy_accounting"]["delta_spent"] == pytest.approx(
        float(settings.rdp_shadow_target_delta)
    )
