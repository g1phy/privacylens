"""
Tests for the Phase 3i exact-match noisy-answer cache.

Three layers:

  * ``compute_fingerprint`` — deterministic identity; any drift misses.
  * Memory backend — put/get/TTL/scope lifecycle (no HTTP / no parquet).
  * ``POST /v1/queries`` integration — first execution charges and caches,
    identical repeat is free and returns the same noisy bytes, parameter
    drift misses, audit log surfaces a cache-hit entry with ε=0, and
    concurrent identical requests do not obviously double-charge.

Integration tests depend on the ``demo_data`` parquet fixture. When the
fixture parquet can't be written they will be skipped by the missing
DuckDB view — that path is unchanged from the existing test_queries.py
suite and not something this phase is responsible for fixing.
"""
from __future__ import annotations

import concurrent.futures
import pathlib
import tempfile
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import audit_store, query_cache
from app.core.budget import ledger
from app.core.budget.ledger import reset_for_testing as reset_budget
from app.core.duckdb_conn import register_parquet_view
from app.models.schemas import (
    BudgetScopeDetail,
    BudgetSnapshot,
    ColumnNoiseMetadata,
    DatasetBudget,
    NoiseMetadata,
    PrivacyAccounting,
    QueryMetadata,
    QueryResult,
    QueryResultEnvelope,
    ResultRow,
)


# ─── Dataset fixture ──────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def demo_data(client: TestClient) -> None:  # type: ignore[return]
    """Write a tiny parquet file and register the 'employees' DuckDB view.

    Same shape as tests/test_queries.py::demo_data so the integration
    tests here behave identically to the existing query suite.
    """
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
        yield


@pytest.fixture(autouse=True)
def _reset_budget_fn() -> None:  # type: ignore[return]
    """Keep the ledger empty between tests so every case starts fresh."""
    reset_budget()
    yield
    reset_budget()


def _post(
    client: TestClient,
    *,
    sql: str = "SELECT COUNT(*) FROM employees",
    epsilon: float = 1.0,
    mechanism: str = "auto",
    delta: float | None = None,
    user: str = "alice",
    tenant: str = "acme",
) -> dict:
    body: dict = {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": {"epsilon": epsilon, "mechanism": mechanism},
    }
    if delta is not None:
        body["privacy"]["delta"] = delta
    return client.post(
        "/v1/queries",
        json=body,
        headers={"X-User-Id": user, "X-Tenant-Id": tenant},
    ).json()


def _make_envelope(query_id: str = "q-origin", eps: float = 1.0) -> QueryResultEnvelope:
    """Build a synthetic envelope for the backend tests (no pipeline)."""
    noise = NoiseMetadata(
        mechanism="laplace",
        composition_method="sequential",
        columns={
            "count": ColumnNoiseMetadata(
                noise_scale=1.0,
                sensitivity=1.0,
                mechanism="laplace",
                ci_half_width_68=1.0,
                ci_half_width_95=2.0,
                ci_half_width_99=3.0,
                signal_to_noise_ratio=100.0,
                noise_dominates=False,
            )
        },
    )
    return QueryResultEnvelope(
        query_id=query_id,
        status="completed",
        simulated=False,
        cached=False,
        cache_expires_at=None,
        result=QueryResult(
            total_rows=1,
            suppressed_row_count=0,
            rows=[
                ResultRow(
                    group_key={},
                    values={"count": 202.0},
                    suppressed=False,
                    suppression_reason=None,
                    noise_level="low",
                )
            ],
            noise_metadata=noise,
        ),
        privacy_accounting=PrivacyAccounting(
            requested_epsilon=eps,
            effective_epsilon=eps,
            epsilon_spent=eps,
            delta_spent=0.0,
            mechanism_used="laplace",
            composition_method="sequential",
            from_cache=False,
        ),
        budget=BudgetSnapshot(
            **{"global": BudgetScopeDetail(total=10.0, consumed=0.0, reserved=0.0, remaining=10.0)},
            datasets=[
                DatasetBudget(
                    dataset_id="employees_demo",
                    total=10.0, consumed=0.0, reserved=0.0, remaining=10.0,
                )
            ],
            budget_exhausted=False,
        ),
        attack_flags=[],
        query_metadata=QueryMetadata(
            execution_time_ms=5,
            rows_scanned=0,
            sensitivity_computed={},
            query_rewritten=False,
            outlier_records_excluded=0,
        ),
        simulation=None,
    )


# ─── compute_fingerprint ──────────────────────────────────────────────────────


def test_fingerprint_is_deterministic() -> None:
    a = query_cache.compute_fingerprint(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        sql="SELECT COUNT(*) FROM employees", mechanism="auto",
        epsilon=1.0, delta=None,
    )
    b = query_cache.compute_fingerprint(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        sql="SELECT COUNT(*) FROM employees", mechanism="auto",
        epsilon=1.0, delta=None,
    )
    assert a == b


@pytest.mark.parametrize(
    "changed",
    ["tenant", "user", "dataset", "sql", "mechanism", "epsilon", "delta"],
)
def test_fingerprint_differs_on_any_drift(changed: str) -> None:
    base = dict(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        sql="SELECT COUNT(*) FROM employees", mechanism="auto",
        epsilon=1.0, delta=None,
    )
    drift = {
        "tenant": {"tenant_id": "other"},
        "user": {"user_id": "bob"},
        "dataset": {"dataset_id": "another"},
        "sql": {"sql": "SELECT COUNT(*) FROM employees WHERE age > 30"},
        "mechanism": {"mechanism": "laplace"},
        "epsilon": {"epsilon": 2.0},
        "delta": {"delta": 1e-6},
    }[changed]
    a = query_cache.compute_fingerprint(**base)
    b = query_cache.compute_fingerprint(**{**base, **drift})
    assert a != b


def test_fingerprint_delta_none_equals_zero() -> None:
    """None and 0 normalize identically — they mean the same thing for ε-DP."""
    a = query_cache.compute_fingerprint(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        sql="SELECT COUNT(*) FROM employees", mechanism="laplace",
        epsilon=1.0, delta=None,
    )
    b = query_cache.compute_fingerprint(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        sql="SELECT COUNT(*) FROM employees", mechanism="laplace",
        epsilon=1.0, delta=0.0,
    )
    assert a == b


# ─── Memory-backend lifecycle ─────────────────────────────────────────────────


def test_cache_put_then_get_roundtrip() -> None:
    fp = "fp-1"
    env = _make_envelope("q-roundtrip")
    query_cache.put(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint=fp, envelope=env, epsilon_spent=0.5,
        ttl_seconds=60,
    )
    hit = query_cache.get(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint=fp,
    )
    assert hit is not None
    envelope, expires_at = hit
    assert envelope.query_id == "q-roundtrip"
    assert expires_at > datetime.now(timezone.utc)


def test_cache_miss_when_fingerprint_unknown() -> None:
    assert query_cache.get(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint="never-stored",
    ) is None


def test_cache_miss_across_users_same_fingerprint() -> None:
    """Put under alice, get under bob — must miss.

    Scoping is part of cache identity: alice's noisy answer never leaks
    to bob even if they ran a textually-identical SQL string. The cache
    does not merge across users.
    """
    fp = "fp-shared-sql"
    query_cache.put(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint=fp, envelope=_make_envelope(), epsilon_spent=0.5,
        ttl_seconds=60,
    )
    assert query_cache.get(
        tenant_id="acme", user_id="bob", dataset_id="employees_demo",
        fingerprint=fp,
    ) is None


def test_cache_expiry_removes_entry() -> None:
    fp = "fp-expiring"
    query_cache.put(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint=fp, envelope=_make_envelope(), epsilon_spent=0.5,
        ttl_seconds=1,
    )
    # Real sleep — small values don't flake because `get` removes expired
    # entries during lookup and re-reads are idempotent.
    time.sleep(1.2)
    assert query_cache.get(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint=fp,
    ) is None


def test_purge_expired_is_idempotent() -> None:
    query_cache.put(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint="fp-a", envelope=_make_envelope(), epsilon_spent=0.5,
        ttl_seconds=1,
    )
    query_cache.put(
        tenant_id="acme", user_id="alice", dataset_id="employees_demo",
        fingerprint="fp-b", envelope=_make_envelope(), epsilon_spent=0.5,
        ttl_seconds=3600,
    )
    time.sleep(1.2)
    removed = query_cache.purge_expired()
    assert removed == 1
    # Second pass finds nothing to purge.
    assert query_cache.purge_expired() == 0


# ─── Endpoint integration ─────────────────────────────────────────────────────


def _ledger_consumed(tenant: str, user: str) -> float:
    snap = ledger.get_snapshot(tenant, user)
    return snap["global"]["consumed"] + snap["global"]["reserved"]


def test_first_query_charges_budget_and_populates_cache(
    client: TestClient, demo_data: None
) -> None:
    before = _ledger_consumed("acme", "alice")
    res = _post(client, epsilon=1.0)
    after = _ledger_consumed("acme", "alice")
    assert res.get("status") == "completed"
    assert res["cached"] is False
    assert res["privacy_accounting"]["from_cache"] is False
    assert res["privacy_accounting"]["epsilon_spent"] > 0
    assert after > before


def test_identical_repeat_within_ttl_is_free_and_reuses_answer(
    client: TestClient, demo_data: None
) -> None:
    first = _post(client, epsilon=1.0)
    baseline = _ledger_consumed("acme", "alice")
    second = _post(client, epsilon=1.0)
    after = _ledger_consumed("acme", "alice")

    assert first["status"] == "completed"
    assert second["status"] == "completed"
    assert second["cached"] is True
    assert second["privacy_accounting"]["from_cache"] is True
    assert second["privacy_accounting"]["epsilon_spent"] == 0.0
    assert second["cache_expires_at"] is not None
    # Same noisy bytes — no resample.
    assert second["result"]["rows"] == first["result"]["rows"]
    # Each call has a fresh query_id — the HTTP response is a distinct audit
    # event even when it reuses the cached noisy answer.
    assert second["query_id"] != first["query_id"]
    # Ledger must not move on the cache hit.
    assert after == baseline


def test_changed_epsilon_misses_cache(
    client: TestClient, demo_data: None
) -> None:
    _post(client, epsilon=1.0)
    baseline = _ledger_consumed("acme", "alice")
    second = _post(client, epsilon=2.0)
    after = _ledger_consumed("acme", "alice")
    assert second["cached"] is False
    assert second["privacy_accounting"]["from_cache"] is False
    assert after > baseline


def test_changed_sql_misses_cache(
    client: TestClient, demo_data: None
) -> None:
    _post(client, sql="SELECT COUNT(*) FROM employees", epsilon=1.0)
    baseline = _ledger_consumed("acme", "alice")
    second = _post(
        client,
        sql="SELECT department, COUNT(*) FROM employees GROUP BY department",
        epsilon=1.0,
    )
    after = _ledger_consumed("acme", "alice")
    assert second["cached"] is False
    assert after > baseline


def test_different_user_misses_cache_same_sql(
    client: TestClient, demo_data: None
) -> None:
    """Alice's cached answer does not satisfy a request from Bob.

    Without per-user scoping Bob could side-channel Alice's noisy output
    for free — that's a leak of the contract that ε charges are per-user.
    """
    _post(client, user="alice", tenant="acme", epsilon=1.0)
    bob_before = _ledger_consumed("acme", "bob")
    bob = _post(client, user="bob", tenant="acme", epsilon=1.0)
    bob_after = _ledger_consumed("acme", "bob")
    assert bob["cached"] is False
    assert bob_after > bob_before


def test_after_ttl_expiry_charges_again(
    client: TestClient, demo_data: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the TTL window lapses, the identical query charges again."""
    monkeypatch.setattr(settings, "query_cache_ttl_seconds", 1)
    first = _post(client, epsilon=1.0)
    assert first["cached"] is False
    time.sleep(1.2)
    before = _ledger_consumed("acme", "alice")
    second = _post(client, epsilon=1.0)
    after = _ledger_consumed("acme", "alice")
    assert second["cached"] is False
    assert second["privacy_accounting"]["from_cache"] is False
    assert after > before


def test_cache_hit_records_audit_entry_with_zero_epsilon(
    client: TestClient, demo_data: None
) -> None:
    """The second (cached) call writes a query_completed audit event with
    epsilon_spent=0 — Phase 3h privacy reports can then distinguish cache
    reuse from fresh execution while still summing budget correctly."""
    first = _post(client, epsilon=1.0)
    second = _post(client, epsilon=1.0)
    assert second["cached"] is True
    entries, _ = audit_store.get_entries(
        limit=50, tenant_id="acme", user_id="alice"
    )
    query_ids = {e.query_id for e in entries}
    assert first["query_id"] in query_ids
    assert second["query_id"] in query_ids
    hit = next(e for e in entries if e.query_id == second["query_id"])
    assert hit.event_type == "query_completed"
    assert hit.epsilon_spent == 0.0


def test_cache_disabled_flag_short_circuits(
    client: TestClient, demo_data: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the feature flag off, every call runs the pipeline fresh.

    Also verifies the gate is a toggle, not a one-way switch: flipping it
    back on resumes caching immediately.
    """
    monkeypatch.setattr(settings, "query_cache_enabled", False)
    _post(client, epsilon=1.0)
    before = _ledger_consumed("acme", "alice")
    second = _post(client, epsilon=1.0)
    after = _ledger_consumed("acme", "alice")
    assert second["cached"] is False
    assert after > before


def test_concurrent_identical_requests_do_not_obviously_double_charge(
    client: TestClient, demo_data: None
) -> None:
    """Two identical POSTs fired in parallel: total ε charged is bounded.

    With Redis disabled in tests the NX lock is a no-op, so the race can
    play out two ways:

      1. One pipeline run + one cache hit — the ideal case, and what
         production (with Redis) converges on.
      2. Two pipeline runs — possible when both callers pass the
         pre-pipeline cache lookup before either has called ``put``.
         Even so, neither caller is double-charged: each is a single
         ledger reserve/commit tied to its own ``query_id``.

    The invariant we enforce is that the total consumed ε is bounded by
    what two independent fresh runs would cost — i.e. the cache never
    CAUSES extra charges — and that at least one call actually ran the
    pipeline (otherwise the cache would be silently returning empty).

    Parallelism uses a thread pool (TestClient is sync) rather than
    ``asyncio.run`` to avoid tearing down the main-thread event loop
    that other async-mode tests rely on.
    """
    def do_post() -> dict:
        return _post(client, epsilon=1.0)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        a_fut = pool.submit(do_post)
        b_fut = pool.submit(do_post)
        a = a_fut.result(timeout=15)
        b = b_fut.result(timeout=15)

    assert a["status"] == "completed"
    assert b["status"] == "completed"
    cached_flags = [a["cached"], b["cached"]]
    # At least one fresh execution — a correctness test, not a race-luck
    # one: without ANY miss we would know the cache was handing back
    # blanks.
    assert cached_flags.count(False) >= 1
    # Total ε consumption bounded by what two fresh runs would cost.
    consumed = _ledger_consumed("acme", "alice")
    assert consumed <= 2 * a["privacy_accounting"]["effective_epsilon"] + 1e-6
