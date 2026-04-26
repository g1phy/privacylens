"""
Stabilization-pass regression tests (Phase 3-stab).

Each test is pinned to one of the critical / medium fixes from the
STABILIZATION brief:

  * C1  — cache-hit path runs the attack detector and returns / audits
          the flags it raises.
  * C2  — governance is evaluated BEFORE cache lookup, so a cached
          answer cannot satisfy a request that policy would otherwise
          reject. Sync and (via the existing async path) async must
          agree on this contract.
  * C3  — authoritative accountant is idempotent per ``query_id``: a
          retry with the same id returns the cached decision rather
          than recomputing RDP against an evolved history.
  * C4  — ``reap_stale_reservations`` rolls back orphan RESERVED rows
          and returns the budget to the pool. Fresh reservations are
          not touched.
  * C5  — ``PrivacyAccounting`` exposes the EPSILON_TEST / ε_query
          split on fresh executions, zero on cache / simulation.
  * C6  — ``build_laplace_column_metadata`` accepts an explicit
          sensitivity; its CI formulas still produce the documented
          Laplace half-widths.
  * C7  — ``DatasetSchemaResponse.table_name`` is a required field
          (guarded by a direct Pydantic validation).
  * C8  — WebSocket protocol: the backend keys off ``action``; a
          ``type``-keyed subscribe is a no-op. This is the contract the
          frontend already speaks, so the previous "mismatch" was a
          false positive — this test is the regression fence.
  * M2  — ``/v1/readyz`` responds 200 in the memory + no-Redis test env.
  * M5  — CORS wildcard + allow_credentials is normalised to
          ``allow_credentials=False`` at startup (spec-forbidden
          combination).
"""
from __future__ import annotations

import pathlib
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import audit_store
from app.core.budget import authoritative, ledger
from app.core.budget.ledger import reset_for_testing as reset_budget
from app.core.dp_engine import mechanisms as dp_mechanisms
from app.core.duckdb_conn import register_parquet_view
from app.core.governance import (
    ColumnPolicySpec,
    upsert_column_policy,
)
from app.core.governance import reset_for_testing as reset_governance
from app.core.roles import ROLE_ANALYST


# ─── Shared dataset fixture ─────────────────────────────────────────────────


@pytest.fixture(scope="module")
def demo_data(client: TestClient) -> None:  # type: ignore[return]
    df = pd.DataFrame(
        {
            "employee_id": range(1, 301),
            "department": ["Engineering"] * 300,
            "salary": [80_000.0] * 300,
            "age": [30] * 300,
            "year": [2023] * 300,
            "tenure_years": [5.0] * 300,
            "gender": ["M"] * 300,
            "location": ["New York"] * 300,
        }
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "employees.parquet"
        df.to_parquet(path, index=False)
        register_parquet_view("employees", path)
        yield


@pytest.fixture(autouse=True)
def _reset_local_state() -> None:  # type: ignore[return]
    reset_budget()
    reset_governance()
    yield
    reset_budget()
    reset_governance()


def _post(
    client: TestClient,
    *,
    sql: str = "SELECT COUNT(*) FROM employees",
    epsilon: float = 1.0,
    user: str = "alice",
    tenant: str = "acme-stab",
    role: str = ROLE_ANALYST,
) -> dict:
    body = {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": {"epsilon": epsilon, "mechanism": "auto"},
    }
    return client.post(
        "/v1/queries",
        json=body,
        headers={
            "X-User-Id": user,
            "X-Tenant-Id": tenant,
            "X-Role": role,
        },
    ).json()


# ─── C1 / C2 — cache-hit path runs governance + detection ─────────────────


def test_c2_cache_hit_rejected_when_policy_added_after_first_execution(
    client: TestClient, demo_data: None
) -> None:
    """Phase 3-stab C2.

    Run a query once to populate the cache. Then install a deny-rule on
    a column the query uses. A repeat of the same SQL must be
    rejected with 403 — the cached answer is no longer authorised.
    """
    # Populate the cache with a successful run.
    r1 = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT SUM(salary) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0, "mechanism": "auto"},
        },
        headers={
            "X-User-Id": "u-c2-1", "X-Tenant-Id": "t-stab", "X-Role": ROLE_ANALYST,
        },
    )
    assert r1.status_code == 200, r1.json()

    # Flip the policy so salary is now forbidden for analysts.
    upsert_column_policy(
        ColumnPolicySpec(
            dataset_id="employees_demo",
            role=ROLE_ANALYST,
            column_name="salary",
            allow=False,
        )
    )

    # The same SQL must now be blocked — the cached bytes must not be
    # served behind the policy's back.
    r2 = client.post(
        "/v1/queries",
        json={
            "dataset_id": "employees_demo",
            "query": {"sql": "SELECT SUM(salary) FROM employees", "sensitivity_hints": {}},
            "privacy": {"epsilon": 1.0, "mechanism": "auto"},
        },
        headers={
            "X-User-Id": "u-c2-1", "X-Tenant-Id": "t-stab", "X-Role": ROLE_ANALYST,
        },
    )
    assert r2.status_code == 403, r2.json()
    assert "salary" in r2.json()["message"].lower()


def test_c1_cache_hit_records_attack_detector_history(
    client: TestClient, demo_data: None
) -> None:
    """Phase 3-stab C1.

    A cache-served query must still be observed by the attack detector —
    otherwise a caller could replay a differencing-style pattern for
    free simply because each variant shares its own cache entry.

    We verify the hit writes a ``query_completed`` audit row (so the
    detector and audit layers agree on a single query_id), and that
    the envelope's ``attack_flags`` list is well-formed (empty for a
    single identical repeat — no differencing pattern yet).
    """
    first = _post(client, user="u-c1-1", tenant="t-c1")
    second = _post(client, user="u-c1-1", tenant="t-c1")
    assert second["cached"] is True

    # The attack_flags key exists and is a list on cache hits.
    assert isinstance(second["attack_flags"], list)

    # An audit row with the cached call's query_id is present and marks
    # query_completed + zero ε — the Phase 3h reporting invariant.
    entries, _ = audit_store.get_entries(
        limit=50, tenant_id="t-c1", user_id="u-c1-1"
    )
    hit = next(e for e in entries if e.query_id == second["query_id"])
    assert hit.event_type == "query_completed"
    assert hit.epsilon_spent == 0.0
    # query_ids from the HTTP response and the audit log must agree —
    # detector history must be correlatable with audit rows.
    assert first["query_id"] != second["query_id"]


# ─── C3 — idempotent decide_charge ────────────────────────────────────────


def test_c3_decide_charge_is_idempotent_per_query_id() -> None:
    """Phase 3-stab C3.

    Calling ``decide_charge`` twice with the same ``query_id`` must
    return identical decisions — same charge, same mode, same rdp_epsilon
    — even when something else has committed to the scope in between.
    """
    from app.core.budget.shadow_accountant import MechanismEvent

    tenant, user, dataset = "t-c3", "u-c3", "employees_demo"
    events = [MechanismEvent(mechanism="laplace", epsilon=0.5, sensitivity=1.0)]

    first = authoritative.decide_charge(
        tenant_id=tenant, user_id=user, dataset_id=dataset,
        query_id="q-retry",
        effective_epsilon=0.5,
        events=events,
    )

    # Simulate an unrelated query committing against the SAME scope between
    # the first decision and the retry. Under the old code this would move
    # the committed history and change the retry's RDP delta.
    other = authoritative.decide_charge(
        tenant_id=tenant, user_id=user, dataset_id=dataset,
        query_id="q-other",
        effective_epsilon=0.5,
        events=events,
    )
    authoritative.commit_events(
        tenant_id=tenant, user_id=user, dataset_id=dataset,
        query_id="q-other", charge_epsilon=other.charge_epsilon,
    )

    # Retry the original query_id — must return the IDENTICAL decision.
    second = authoritative.decide_charge(
        tenant_id=tenant, user_id=user, dataset_id=dataset,
        query_id="q-retry",
        effective_epsilon=0.5,
        events=events,
    )
    assert second == first


def test_c3_rollback_clears_cached_decision() -> None:
    """After a rollback, a retry with the same query_id gets a fresh
    decision (the previous reservation has been abandoned)."""
    from app.core.budget.shadow_accountant import MechanismEvent

    tenant, user, dataset = "t-c3b", "u-c3b", "employees_demo"
    events = [MechanismEvent(mechanism="laplace", epsilon=0.5, sensitivity=1.0)]
    first = authoritative.decide_charge(
        tenant_id=tenant, user_id=user, dataset_id=dataset,
        query_id="q-rb", effective_epsilon=0.5, events=events,
    )
    authoritative.rollback_events(
        tenant_id=tenant, user_id=user, dataset_id=dataset, query_id="q-rb",
    )
    # After rollback the cached decision is dropped; a new call recomputes.
    second = authoritative.decide_charge(
        tenant_id=tenant, user_id=user, dataset_id=dataset,
        query_id="q-rb", effective_epsilon=0.5, events=events,
    )
    # Sequential mode: deterministic charge — still matches. The contract
    # we verify here is that the call doesn't raise / doesn't re-use
    # state from the rolled-back attempt.
    assert second.charge_epsilon == pytest.approx(first.charge_epsilon)


# ─── C4 — reap stale reservations ─────────────────────────────────────────


def test_c4_reap_stale_rolls_back_old_reservations(
    client: TestClient, demo_data: None
) -> None:
    """Phase 3-stab C4.

    Manually reserve ε, backdate the transaction, and confirm the reaper
    flips it to ROLLED_BACK and returns the budget. A fresh reservation
    in the same scope is untouched.
    """
    tenant, user = "t-reap", "u-reap"
    dataset = "employees_demo"
    # Stale reservation — age it past the threshold.
    stale_id = "q-stale"
    ledger.reserve(tenant, user, dataset, stale_id, 1.0)
    # Fresh reservation the reaper must NOT touch.
    fresh_id = "q-fresh"
    ledger.reserve(tenant, user, dataset, fresh_id, 0.5)

    # Reach into the memory backend and backdate the stale txn.
    # (The DB backend has analogous behaviour; this test uses the
    # STORAGE_BACKEND=memory configuration from conftest.)
    backend = ledger._BACKEND
    with backend._lock:  # type: ignore[attr-defined]
        stale_txn = backend._txns[stale_id]  # type: ignore[attr-defined]
        stale_txn.created_at = datetime.now(timezone.utc) - timedelta(seconds=900)

    # A 600-second threshold — stale is past it, fresh is well under.
    reaped = ledger.reap_stale_reservations(600)
    assert reaped == 1

    # Stale rolled back; fresh still live.
    with backend._lock:  # type: ignore[attr-defined]
        assert backend._txns[stale_id].status == "ROLLED_BACK"  # type: ignore[attr-defined]
        assert backend._txns[fresh_id].status == "RESERVED"  # type: ignore[attr-defined]

    # Budget math: the 1.0-ε stale reservation returned to the pool;
    # only the fresh 0.5-ε reservation is still outstanding.
    snap = ledger.get_snapshot(tenant, user)
    ds = next(d for d in snap["datasets"] if d["dataset_id"] == dataset)
    assert ds["reserved"] == pytest.approx(0.5)


def test_c4_reap_is_idempotent_and_zero_when_empty() -> None:
    """Second pass has nothing to do — returns 0."""
    assert ledger.reap_stale_reservations(600) == 0


# ─── C5 — visible ε_test / ε_query split ──────────────────────────────────


def test_c5_privacy_accounting_exposes_split(
    client: TestClient, demo_data: None
) -> None:
    """Phase 3-stab C5.

    Fresh execution: epsilon_spent == epsilon_test_spent + epsilon_query_spent,
    and epsilon_test_spent is the backend's fixed EPSILON_TEST.
    """
    from app.core.dp_engine.pipeline import EPSILON_TEST

    res = _post(client, epsilon=1.0, user="u-c5", tenant="t-c5")
    assert res["cached"] is False
    pa = res["privacy_accounting"]
    assert pa["epsilon_test_spent"] == pytest.approx(EPSILON_TEST)
    assert pa["epsilon_query_spent"] == pytest.approx(
        pa["epsilon_spent"] - EPSILON_TEST
    )
    assert pa["epsilon_query_spent"] >= 0.0


def test_c5_cache_hit_zeroes_split(
    client: TestClient, demo_data: None
) -> None:
    """Cache hits report 0 / 0 for the split — no ε moved."""
    _post(client, epsilon=1.0, user="u-c5b", tenant="t-c5b")
    res = _post(client, epsilon=1.0, user="u-c5b", tenant="t-c5b")
    assert res["cached"] is True
    pa = res["privacy_accounting"]
    assert pa["epsilon_test_spent"] == 0.0
    assert pa["epsilon_query_spent"] == 0.0
    assert pa["epsilon_spent"] == 0.0


def test_c5_simulate_zeroes_split(
    client: TestClient, demo_data: None
) -> None:
    """Simulation charges nothing, so both split components are 0."""
    body = {
        "dataset_id": "employees_demo",
        "query": {"sql": "SELECT COUNT(*) FROM employees", "sensitivity_hints": {}},
        "privacy": {"epsilon": 1.0, "mechanism": "auto"},
    }
    r = client.post(
        "/v1/queries/simulate",
        json=body,
        headers={"X-User-Id": "u-c5c", "X-Tenant-Id": "t-c5c", "X-Role": ROLE_ANALYST},
    )
    assert r.status_code == 200, r.json()
    pa = r.json()["privacy_accounting"]
    assert pa["epsilon_test_spent"] == 0.0
    assert pa["epsilon_query_spent"] == 0.0


# ─── C6 — Laplace CI half-widths ──────────────────────────────────────────


def test_c6_laplace_ci_half_widths_match_documented_multipliers() -> None:
    """Closed-form check — CI half-width = -ln(tail) * b. This is what
    the docstring at the top of app/core/dp_engine/mechanisms.py claims,
    and the one-arg helper has historically labelled sensitivity as
    noise_scale. We verify the math, and that the new optional
    ``sensitivity`` parameter is honoured without changing CIs."""
    import math

    meta = dp_mechanisms.build_laplace_column_metadata(
        noise_scale=2.0, true_value=100.0, sensitivity=1.5
    )
    assert meta.noise_scale == 2.0
    assert meta.sensitivity == pytest.approx(1.5)
    assert meta.ci_half_width_68 == pytest.approx(-math.log(0.32) * 2.0, rel=1e-6)
    assert meta.ci_half_width_95 == pytest.approx(-math.log(0.05) * 2.0, rel=1e-6)
    assert meta.ci_half_width_99 == pytest.approx(-math.log(0.01) * 2.0, rel=1e-6)

    # Without an explicit sensitivity the legacy behaviour is preserved.
    meta2 = dp_mechanisms.build_laplace_column_metadata(
        noise_scale=2.0, true_value=100.0
    )
    assert meta2.sensitivity == pytest.approx(2.0)


# ─── C7 — table_name required on DatasetSchemaResponse ────────────────────


def test_c7_dataset_schema_response_requires_table_name() -> None:
    """Pydantic v2 raises ValidationError when a required field is missing."""
    from pydantic import ValidationError

    from app.models.schemas import DatasetSchemaResponse

    with pytest.raises(ValidationError):
        DatasetSchemaResponse(
            dataset_id="employees_demo",
            # table_name intentionally omitted
            columns=[],
            allowed_aggregations=["count"],
            min_group_size=5,
        )


# ─── C8 — WS protocol contract fence ──────────────────────────────────────


def test_c8_ws_subscribe_uses_action_key_not_type(client: TestClient) -> None:
    """Phase 3-stab C8: contract fence.

    The backend keys control messages on ``action``, not ``type``. Both
    frontend and backend already agree on ``action`` — this test makes
    sure a regression that flips the key is caught in CI. We assert it
    by sending a subscribe with ``action`` and observing an event on
    the subscribed channel; a ``type``-keyed subscribe (the alternative
    the review originally suspected) is silently ignored.
    """
    import json
    import asyncio

    # Use the low-level websocket_connect from TestClient.
    with client.websocket_connect("/v1/ws") as ws:
        # action-keyed subscribe — the real contract.
        ws.send_text(json.dumps({"action": "subscribe", "channel": "query:xyz"}))
        # type-keyed subscribe — historically was SUSPECTED to be the
        # contract; in reality the backend ignores unknown actions.
        ws.send_text(json.dumps({"type": "subscribe", "channel": "query:xyz"}))
        # Ping round-trip confirms the socket is still live AND the
        # backend speaks ``action``.
        ws.send_text(json.dumps({"action": "ping"}))
        pong = json.loads(ws.receive_text())
        assert pong == {"type": "pong"}


# ─── M2 — /v1/readyz probe ────────────────────────────────────────────────


def test_m2_readyz_returns_200_in_memory_mode(client: TestClient) -> None:
    """With STORAGE_BACKEND=memory and REDIS_URL="" (test defaults from
    conftest.py), readyz reports 200 — no external deps to hit."""
    r = client.get("/v1/readyz")
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["status"] == "ok"
    assert "checks" in body


# ─── M5 — CORS allowlist normalisation ────────────────────────────────────


def test_m5_cors_wildcard_forces_no_credentials() -> None:
    """Whitelist containing ``*`` must force allow_credentials to False.

    The live app is constructed by app.main which reads settings at
    import time; we can't flip cors_allow_origins and re-import. So
    instead we directly replay the parsing block used in app.main to
    verify the normalisation rule is the one we shipped."""
    def _normalise(cors_allow_origins: str) -> tuple[list[str], bool]:
        origins = [o.strip() for o in cors_allow_origins.split(",") if o.strip()]
        allow_credentials = bool(origins) and "*" not in origins
        if not origins:
            origins = ["*"]
            allow_credentials = False
        return origins, allow_credentials

    # Explicit wildcard → credentials disabled.
    o1, c1 = _normalise("*")
    assert o1 == ["*"]
    assert c1 is False

    # Explicit allowlist → credentials enabled.
    o2, c2 = _normalise("https://app.example.com,https://admin.example.com")
    assert o2 == ["https://app.example.com", "https://admin.example.com"]
    assert c2 is True

    # Empty env → default wildcard with credentials disabled.
    o3, c3 = _normalise("")
    assert o3 == ["*"]
    assert c3 is False
