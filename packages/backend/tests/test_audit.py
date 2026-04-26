"""
Tests for app/core/audit_store.py and app/api/audit.py

Covers:
  - GET /v1/audit returns empty list initially
  - GET /v1/audit returns entries after record_query
  - GET /v1/audit pagination (limit + cursor)
  - GET /v1/queries/{id} returns 404 for unknown ID
  - GET /v1/queries/{id} returns stored envelope
  - audit_store.get_entries returns newest-first order
  - audit_store.get_entries cursor pagination
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import audit_store
from app.main import app
from app.models.schemas import (
    AttackFlag,
    BudgetScopeDetail,
    BudgetSnapshot,
    ColumnNoiseMetadata,
    DatasetBudget,
    MechanismType,
    NoiseMetadata,
    PrivacyAccounting,
    QueryMetadata,
    QueryResult,
    QueryResultEnvelope,
)


# ─── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def clear_store():
    audit_store.reset_for_testing()
    yield
    audit_store.reset_for_testing()


@pytest.fixture(scope="module")
def client() -> TestClient:
    with TestClient(app) as c:
        yield c


def _budget_snapshot() -> BudgetSnapshot:
    scope = BudgetScopeDetail(total=10.0, consumed=0.5, remaining=9.5, reserved=0.0)
    return BudgetSnapshot(
        **{"global": scope},
        datasets=[DatasetBudget(dataset_id="employees_demo", total=10.0, consumed=0.5, remaining=9.5, reserved=0.0)],
        budget_exhausted=False,
    )


def _accounting() -> PrivacyAccounting:
    return PrivacyAccounting(
        requested_epsilon=0.5,
        effective_epsilon=0.5,
        epsilon_spent=0.5,
        delta_spent=0.0,
        mechanism_used="laplace",
        composition_method="sequential",
        from_cache=False,
    )


def _metadata() -> QueryMetadata:
    return QueryMetadata(
        execution_time_ms=42,
        rows_scanned=1000,
        sensitivity_computed={},
        query_rewritten=False,
        outlier_records_excluded=0,
    )


def _noise_meta() -> NoiseMetadata:
    col = ColumnNoiseMetadata(
        noise_scale=1.0,
        sensitivity=1.0,
        mechanism="laplace",
        ci_half_width_68=1.0,
        ci_half_width_95=2.0,
        ci_half_width_99=3.0,
        signal_to_noise_ratio=5.0,
        noise_dominates=False,
    )
    return NoiseMetadata(mechanism="laplace", composition_method="sequential", columns={"count": col})


def _make_envelope(query_id: str) -> QueryResultEnvelope:
    return QueryResultEnvelope(
        query_id=query_id,
        status="completed",
        simulated=False,
        cached=False,
        cache_expires_at=None,
        result=QueryResult(rows=[], total_rows=0, suppressed_row_count=0, noise_metadata=_noise_meta()),
        privacy_accounting=_accounting(),
        budget=_budget_snapshot(),
        attack_flags=[],
        query_metadata=_metadata(),
        simulation=None,
    )


# ─── audit_store unit tests ───────────────────────────────────────────────────


def test_audit_store_empty_initially():
    entries, cursor = audit_store.get_entries()
    assert entries == []
    assert cursor is None


def test_audit_store_record_and_retrieve():
    audit_store.record_query(
        query_id="q1",
        dataset_id="employees_demo",
        epsilon_spent=0.5,
        query_fingerprint="fp1",
        attack_flags=[],
    )
    entries, _ = audit_store.get_entries()
    assert len(entries) == 1
    assert entries[0].query_id == "q1"
    assert entries[0].epsilon_spent == 0.5


def test_audit_store_newest_first_order():
    for i in range(3):
        audit_store.record_query(
            query_id=f"q{i}",
            dataset_id="employees_demo",
            epsilon_spent=0.1,
            query_fingerprint=f"fp{i}",
            attack_flags=[],
        )
    entries, _ = audit_store.get_entries()
    # newest appended last → reversed → q2 is first
    assert entries[0].query_id == "q2"
    assert entries[-1].query_id == "q0"


def test_audit_store_pagination_cursor():
    for i in range(5):
        audit_store.record_query(
            query_id=f"q{i}",
            dataset_id="employees_demo",
            epsilon_spent=0.1,
            query_fingerprint=f"fp{i}",
            attack_flags=[],
        )
    page1, next_cursor = audit_store.get_entries(limit=3)
    assert len(page1) == 3
    assert next_cursor == "3"

    page2, next_cursor2 = audit_store.get_entries(limit=3, cursor=next_cursor)
    assert len(page2) == 2
    assert next_cursor2 is None


def test_audit_store_attack_flags_stored():
    flag = AttackFlag(
        type="differencing",
        severity="warning",
        description="test",
        related_query_ids=["prev-q"],
        mitigation_applied="noise_injection",
    )
    audit_store.record_query(
        query_id="q1",
        dataset_id="employees_demo",
        epsilon_spent=0.5,
        query_fingerprint="fp1",
        attack_flags=[flag],
    )
    entries, _ = audit_store.get_entries()
    assert len(entries[0].attack_flags) == 1
    assert entries[0].attack_flags[0].type == "differencing"


def test_audit_store_result_store_and_retrieve():
    envelope = _make_envelope("q-stored")
    audit_store.store_result("q-stored", envelope)
    result = audit_store.get_result("q-stored")
    assert result is not None
    assert result.query_id == "q-stored"


def test_audit_store_get_result_unknown_returns_none():
    assert audit_store.get_result("no-such-id") is None


# ─── GET /v1/audit endpoint tests ─────────────────────────────────────────────


def test_get_audit_empty(client):
    resp = client.get("/v1/audit")
    assert resp.status_code == 200
    data = resp.json()
    assert data["entries"] == []
    assert data["total"] == 0
    assert data["next_cursor"] is None


def test_get_audit_returns_recorded_entry(client):
    audit_store.record_query(
        query_id="q-api-test",
        dataset_id="employees_demo",
        epsilon_spent=1.0,
        query_fingerprint="fp-api",
        attack_flags=[],
    )
    resp = client.get("/v1/audit")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    entry = data["entries"][0]
    assert entry["query_id"] == "q-api-test"
    assert entry["epsilon_spent"] == 1.0
    assert entry["dataset_id"] == "employees_demo"


def test_get_audit_limit_param(client):
    for i in range(10):
        audit_store.record_query(
            query_id=f"bulk-{i}",
            dataset_id="employees_demo",
            epsilon_spent=0.1,
            query_fingerprint=f"fp-{i}",
            attack_flags=[],
        )
    resp = client.get("/v1/audit?limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["entries"]) == 5
    assert data["next_cursor"] == "5"


def test_get_audit_cursor_pagination(client):
    for i in range(7):
        audit_store.record_query(
            query_id=f"page-{i}",
            dataset_id="employees_demo",
            epsilon_spent=0.1,
            query_fingerprint=f"fp-{i}",
            attack_flags=[],
        )
    resp1 = client.get("/v1/audit?limit=4")
    cursor = resp1.json()["next_cursor"]
    assert cursor is not None

    resp2 = client.get(f"/v1/audit?limit=4&cursor={cursor}")
    data2 = resp2.json()
    assert len(data2["entries"]) == 3
    assert data2["next_cursor"] is None


# ─── GET /v1/queries/{id} endpoint tests ──────────────────────────────────────


def test_get_query_not_found(client):
    resp = client.get("/v1/queries/no-such-id")
    assert resp.status_code == 404


def test_get_query_returns_stored_envelope(client):
    envelope = _make_envelope("env-q1")
    audit_store.store_result("env-q1", envelope)

    resp = client.get("/v1/queries/env-q1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["query_id"] == "env-q1"
    assert data["status"] == "completed"
    assert data["simulated"] is False
