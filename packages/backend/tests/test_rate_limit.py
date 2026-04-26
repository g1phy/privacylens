"""
Rate-limit tests — exercise the fixed-window limiter via HTTP.

With REDIS_URL empty (see conftest.py), these run against the in-process
counter fallback, which is what single-replica dev uses anyway. The limit
is lowered via monkeypatch so we don't have to fire 120 requests.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import rate_limit


def test_rate_limit_module_counter_exceeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unit test for check_and_increment — no HTTP involved."""
    import asyncio

    rate_limit.reset_for_testing()
    allowed_counts = []
    for _ in range(3):
        allowed, count = asyncio.get_event_loop().run_until_complete(
            rate_limit.check_and_increment("t", "u", limit=2)
        )
        allowed_counts.append(allowed)
    assert allowed_counts == [True, True, False]


def test_rate_limit_429_on_query_endpoint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /v1/queries returns 429 once the per-minute cap is reached."""
    monkeypatch.setattr(settings, "rate_limit_requests_per_minute", 2)
    rate_limit.reset_for_testing()

    body = {
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0},
    }
    headers = {"X-User-Id": "rl-user", "X-Tenant-Id": "rl-tenant"}

    # First two may 4xx/5xx on SQL/dataset setup — we only care that they
    # aren't rate-limited.
    r1 = client.post("/v1/queries", json=body, headers=headers)
    r2 = client.post("/v1/queries", json=body, headers=headers)
    assert r1.status_code != 429
    assert r2.status_code != 429

    r3 = client.post("/v1/queries", json=body, headers=headers)
    assert r3.status_code == 429
    payload = r3.json()
    assert payload["error"] == "RATE_LIMITED"


def test_rate_limit_disabled_flag(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When rate_limit_enabled=False, the cap never triggers."""
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    monkeypatch.setattr(settings, "rate_limit_requests_per_minute", 1)
    rate_limit.reset_for_testing()

    body = {
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 0.5},
    }
    headers = {"X-User-Id": "noflag", "X-Tenant-Id": "noflag"}

    for _ in range(3):
        r = client.post("/v1/queries", json=body, headers=headers)
        assert r.status_code != 429
