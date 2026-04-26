"""
Gaussian mechanism validation tests (Phase 3d).

These exercise the HTTP layer to confirm:

* ``mechanism="gaussian"`` without ``delta`` → HTTP 400.
* ``delta`` outside (0, 1) → HTTP 400, for both Gaussian and Laplace.
* ``mechanism="laplace"`` with no ``delta`` → HTTP 200 (regression
  guardrail: the Laplace path must not accidentally require δ).
* Unknown mechanism names → HTTP 422 (Pydantic validation) so callers
  can't sneak in "exponential" before Phase 3e.
* ``decide_charge`` rejects a ``MechanismEvent`` with ``mechanism="gaussian"``
  but ``delta`` unset when it routes through RDP composition (fail-closed
  under mode=rdp; swallowed under mode=shadow).

The tests run against an employees_demo DuckDB view; the fixture is a
copy of the one in ``test_queries.py`` because those module-scoped
fixtures aren't shared across files.
"""
from __future__ import annotations

import pathlib
import tempfile

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core.budget import authoritative, shadow_accountant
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


def _body(privacy: dict) -> dict:
    return {
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": privacy,
        "options": {"async": False, "min_group_size": 5},
    }


# ─── Sync HTTP validation ───────────────────────────────────────────────────


def _error_message(response) -> str:
    """Extract a searchable error string from a FastAPI error response.

    The app's exception handler reshapes HTTPException into an
    ``ErrorResponse`` ({error, message, details, request_id}); Pydantic
    422s keep the default FastAPI ``detail`` array. Handle both so tests
    can assert on error text without caring which handler fired.
    """
    body = response.json()
    if isinstance(body, dict):
        if "message" in body:
            return str(body["message"]).lower()
        if "detail" in body:
            return str(body["detail"]).lower()
    return str(body).lower()


def test_gaussian_without_delta_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "gaussian"}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v1"},
    )
    assert r.status_code == 400
    assert "delta" in _error_message(r)


def test_gaussian_with_zero_delta_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "gaussian", "delta": 0.0}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v2"},
    )
    assert r.status_code == 400


def test_gaussian_with_unit_delta_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "gaussian", "delta": 1.0}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v3"},
    )
    assert r.status_code == 400


def test_gaussian_with_negative_delta_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "gaussian", "delta": -0.1}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v4"},
    )
    assert r.status_code == 400


def test_gaussian_with_large_delta_rejected(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "gaussian", "delta": 1.5}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v5"},
    )
    assert r.status_code == 400


def test_gaussian_valid_delta_accepted(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "gaussian", "delta": 1e-5}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v6"},
    )
    assert r.status_code == 200


def test_laplace_without_delta_accepted(client: TestClient, demo_data) -> None:
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v7"},
    )
    assert r.status_code == 200


def test_laplace_with_out_of_range_delta_rejected(
    client: TestClient, demo_data,
) -> None:
    """Supplying δ=1.5 even on a Laplace query is rejected — we don't
    silently discard obviously-wrong numbers."""
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "laplace", "delta": 1.5}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v8"},
    )
    assert r.status_code == 400


def test_unknown_mechanism_rejected_by_schema(client: TestClient, demo_data) -> None:
    """'exponential' isn't in the mechanism literal → Pydantic 422."""
    r = client.post(
        "/v1/queries",
        json=_body({"epsilon": 1.0, "mechanism": "exponential"}),
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v9"},
    )
    assert r.status_code == 422


# ─── Async path validates identically ───────────────────────────────────────


def test_async_gaussian_without_delta_rejected(
    client: TestClient, demo_data,
) -> None:
    body = _body({"epsilon": 1.0, "mechanism": "gaussian"})
    body["options"]["async"] = True
    r = client.post(
        "/v1/queries",
        json=body,
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v10"},
    )
    assert r.status_code == 400


def test_async_gaussian_out_of_range_delta_rejected(
    client: TestClient, demo_data,
) -> None:
    body = _body({"epsilon": 1.0, "mechanism": "gaussian", "delta": 2.0})
    body["options"]["async"] = True
    r = client.post(
        "/v1/queries",
        json=body,
        headers={"X-Tenant-Id": "t1", "X-User-Id": "u-v11"},
    )
    assert r.status_code == 400


# ─── Accountant-layer guards ─────────────────────────────────────────────────


def test_shadow_rejects_gaussian_event_without_delta_in_rdp_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed Gaussian event with δ=None must fail closed under
    accountant_mode=rdp."""
    monkeypatch.setattr(settings, "accountant_mode", "rdp")
    events = [
        shadow_accountant.MechanismEvent(
            mechanism="gaussian", sensitivity=1.0, epsilon=0.5, delta=None,
        ),
    ]
    with pytest.raises(authoritative.AuthoritativeAccountantError):
        authoritative.decide_charge(
            tenant_id="t", user_id="u", dataset_id="employees_demo",
            query_id="q-bad", effective_epsilon=0.5, events=events,
            mechanism_type="gaussian", delta=0.0,
        )


def test_shadow_accepts_gaussian_event_with_valid_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "accountant_mode", "rdp")
    events = [
        shadow_accountant.MechanismEvent(
            mechanism="gaussian", sensitivity=1.0, epsilon=0.5, delta=1e-5,
        ),
    ]
    decision = authoritative.decide_charge(
        tenant_id="t", user_id="u", dataset_id="employees_demo",
        query_id="q-ok", effective_epsilon=0.5, events=events,
        mechanism_type="gaussian", delta=1e-5,
    )
    assert decision.mode == "rdp"
    assert decision.charge_epsilon > 0.0
    assert decision.mechanism_type == "gaussian"
