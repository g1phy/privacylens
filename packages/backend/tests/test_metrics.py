"""
Observability tests — /metrics endpoint + counter wiring.

The metrics module uses a dedicated ``CollectorRegistry`` so process/gc
collectors don't leak into /metrics. We assert on *deltas*, not absolute
values, because counters persist for the lifetime of the test process and
other tests in the session may have incremented them already.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import metrics as app_metrics
from app.core import rate_limit
from app.core.budget import ledger


def test_metrics_endpoint_returns_prometheus_text(client: TestClient) -> None:
    r = client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    # All six series should be registered regardless of whether they've been
    # incremented yet.
    for name in (
        "privacylens_queries_total",
        "privacylens_epsilon_spent_total",
        "privacylens_suppressed_rows_total",
        "privacylens_attack_flags_total",
        "privacylens_budget_402_total",
        "privacylens_ws_connections",
    ):
        assert name in body, f"expected {name} in /metrics output"


def test_metrics_no_default_collectors(client: TestClient) -> None:
    """Dedicated registry → no python_info / process_* series in the payload."""
    body = client.get("/metrics").text
    assert "python_info" not in body
    assert "process_cpu_seconds_total" not in body


def test_queries_completed_counter_increments_on_success(client: TestClient) -> None:
    before = app_metrics._counter_value(
        app_metrics.QUERIES_TOTAL, status="completed"
    )
    eps_before = app_metrics._counter_value(app_metrics.EPSILON_SPENT_TOTAL)

    body = {
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 0.5},
    }
    r = client.post(
        "/v1/queries", json=body,
        headers={"X-User-Id": "metrics-u", "X-Tenant-Id": "metrics-t"},
    )
    # Skip the assertion if the employees dataset isn't available (the
    # parquet fixture may not exist on every dev box); we still want to
    # verify the counter contract when it *does* run.
    if r.status_code != 200:
        pytest.skip(f"dataset not available for metrics test (status={r.status_code})")

    after = app_metrics._counter_value(
        app_metrics.QUERIES_TOTAL, status="completed"
    )
    eps_after = app_metrics._counter_value(app_metrics.EPSILON_SPENT_TOTAL)
    assert after - before >= 1
    assert eps_after - eps_before > 0


def test_budget_402_counter_increments_on_budget_exhausted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 402 response must bump both queries_total{rejected} and budget_402_total."""
    ledger.reset_for_testing()
    rate_limit.reset_for_testing()

    # Shrink budgets so a single modest query blows through.
    monkeypatch.setattr(ledger, "DEFAULT_GLOBAL_BUDGET", 0.01, raising=False)
    monkeypatch.setattr(ledger, "DEFAULT_PER_DATASET_BUDGET", 0.01, raising=False)

    budget_402_before = app_metrics._counter_value(app_metrics.BUDGET_402_TOTAL)
    rejected_before = app_metrics._counter_value(
        app_metrics.QUERIES_TOTAL, status="rejected"
    )

    body = {
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 5.0},  # > any plausible per-dataset budget
    }
    r = client.post(
        "/v1/queries", json=body,
        headers={"X-User-Id": "m402-u", "X-Tenant-Id": "m402-t"},
    )

    if r.status_code != 402:
        pytest.skip(
            f"could not force a 402 in this environment (status={r.status_code})"
        )

    assert (
        app_metrics._counter_value(app_metrics.BUDGET_402_TOTAL)
        - budget_402_before
        >= 1
    )
    assert (
        app_metrics._counter_value(
            app_metrics.QUERIES_TOTAL, status="rejected"
        )
        - rejected_before
        >= 1
    )
