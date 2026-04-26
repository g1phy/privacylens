"""
Phase 3b — RDP shadow accountant tests.

What we pin down here:

* Shadow accounting is a DIAGNOSTIC channel. It must not influence the
  sequential accountant's budget, ledger, or API responses.
* ``ENABLE_RDP_SHADOW=false`` disables the whole thing — no log, no state
  update, no compute work.
* A failure inside the shadow path is swallowed (``logger.warning``) and
  the caller sees ``None`` — never an exception bubbling up.
* The structured log line carries the exact keys the Phase-3b brief
  lists: ``event``, ``sequential_epsilon``, ``rdp_epsilon``, ``delta``,
  ``request_id``, ``user_id``, ``query_id``.
* Cumulative state grows monotonically across successive queries so
  operators can compare totals over time.
* The pipeline's ``_emit_shadow_accounting`` helper builds one Laplace
  event per aggregation plus one for the suppression threshold, and
  forwards them correctly.

We test the shadow module directly rather than via the full HTTP +
DuckDB path — exercising the pipeline's real query execution needs the
demo parquet file and is covered by the wider ``test_api.py`` suite.
"""
from __future__ import annotations

import logging
import math

import pytest

from app.config import settings
from app.core import request_context
from app.core.budget import ledger, shadow_accountant
from app.core.dp_engine import pipeline


# ─── Minimal helpers ─────────────────────────────────────────────────────────


def _laplace(eps: float, sensitivity: float = 1.0) -> shadow_accountant.MechanismEvent:
    return shadow_accountant.MechanismEvent(
        mechanism="laplace", sensitivity=sensitivity, epsilon=eps
    )


def _fresh_scope(suffix: str) -> tuple[str, str, str]:
    """Unique (tenant, user, dataset) so Hypothesis / parametrised runs
    don't contaminate each other's cumulative totals."""
    return ("t-" + suffix, "u-" + suffix, "employees_demo")


# ─── Feature flag behaviour ──────────────────────────────────────────────────


def test_shadow_returns_none_when_flag_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "enable_rdp_shadow", False)
    t, u, d = _fresh_scope("flag-off")
    out = shadow_accountant.record_query(
        tenant_id=t, user_id=u, dataset_id=d,
        query_id="q1", request_id="r1",
        requested_epsilon=1.0, effective_epsilon=1.0,
        mechanism_events=[_laplace(0.5), _laplace(0.5)],
        simulated=False,
    )
    assert out is None
    # And no state change — disabled means inert.
    assert shadow_accountant.get_cumulative_for_testing(t, u, d) == (0.0, 0)


def test_shadow_skips_simulated_queries() -> None:
    t, u, d = _fresh_scope("sim")
    out = shadow_accountant.record_query(
        tenant_id=t, user_id=u, dataset_id=d,
        query_id="q-sim", request_id="r-sim",
        requested_epsilon=1.0, effective_epsilon=1.0,
        mechanism_events=[_laplace(0.5)],
        simulated=True,
    )
    assert out is None
    assert shadow_accountant.get_cumulative_for_testing(t, u, d) == (0.0, 0)


def test_shadow_skips_when_no_events() -> None:
    t, u, d = _fresh_scope("no-events")
    out = shadow_accountant.record_query(
        tenant_id=t, user_id=u, dataset_id=d,
        query_id="q-empty", request_id="r-empty",
        requested_epsilon=0.0, effective_epsilon=0.0,
        mechanism_events=[],
        simulated=False,
    )
    assert out is None


# ─── Happy path ──────────────────────────────────────────────────────────────


def test_shadow_computes_finite_rdp_result() -> None:
    t, u, d = _fresh_scope("happy")
    out = shadow_accountant.record_query(
        tenant_id=t, user_id=u, dataset_id=d,
        query_id="q-happy", request_id="r-happy",
        requested_epsilon=1.0, effective_epsilon=1.0,
        # Suppression + one aggregation @ ε_query=0.5
        mechanism_events=[_laplace(0.5), _laplace(0.5)],
        simulated=False,
    )
    assert out is not None
    assert out.sequential_epsilon == pytest.approx(1.0)
    assert math.isfinite(out.rdp_epsilon)
    assert out.rdp_epsilon > 0
    assert out.target_delta == pytest.approx(settings.rdp_shadow_target_delta)
    # delta = sequential - rdp; for pure-Laplace at small δ they are
    # close but RDP may be slightly higher (see notes in
    # shadow_accountant.py). Sanity-check it's within a plausible
    # multiplicative envelope rather than asserting a strict ordering.
    assert abs(out.delta) <= max(0.5, 2 * out.sequential_epsilon)


def test_shadow_cumulative_grows_across_queries() -> None:
    t, u, d = _fresh_scope("cumulative")
    for i in range(3):
        shadow_accountant.record_query(
            tenant_id=t, user_id=u, dataset_id=d,
            query_id=f"q-{i}", request_id=f"r-{i}",
            requested_epsilon=1.0, effective_epsilon=1.0,
            mechanism_events=[_laplace(0.5), _laplace(0.5)],
            simulated=False,
        )
    seq_total, n_events = shadow_accountant.get_cumulative_for_testing(t, u, d)
    assert seq_total == pytest.approx(3.0)
    assert n_events == 6  # 3 queries × 2 events each


def test_shadow_logs_structured_event_with_required_keys(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The brief names these keys as required; pin them so a later
    refactor can't silently drop a field the log pipeline depends on."""
    t, u, d = _fresh_scope("log-keys")
    with caplog.at_level(logging.INFO, logger="app.dp.shadow"):
        shadow_accountant.record_query(
            tenant_id=t, user_id=u, dataset_id=d,
            query_id="q-log", request_id="r-log",
            requested_epsilon=1.0, effective_epsilon=1.0,
            mechanism_events=[_laplace(0.5), _laplace(0.5)],
            simulated=False,
        )
    records = [r for r in caplog.records if r.name == "app.dp.shadow"]
    assert records, "shadow accountant did not emit a log record"
    rec = records[-1]
    assert getattr(rec, "event", None) == "dp_accounting_shadow"
    # Spot-check the keys mentioned in the Phase-3b brief.
    for key in (
        "sequential_epsilon",
        "rdp_epsilon",
        "delta",
        "request_id",
        "user_id",
        "query_id",
        "requested_epsilon",
        "effective_epsilon",
        "target_delta",
    ):
        assert hasattr(rec, key), f"missing key '{key}' on shadow log record"
    assert getattr(rec, "request_id") == "r-log"
    assert getattr(rec, "user_id") == "u-log-keys"
    assert getattr(rec, "query_id") == "q-log"


# ─── Safety: shadow cannot affect sequential / ledger / envelope ─────────────


def test_shadow_exception_is_swallowed(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def _boom(*_a, **_kw):  # noqa: ANN401
        raise RuntimeError("simulated RDP failure")

    monkeypatch.setattr(shadow_accountant, "_compose_rdp_epsilon", _boom)

    t, u, d = _fresh_scope("exc")
    with caplog.at_level(logging.WARNING, logger="app.dp.shadow"):
        out = shadow_accountant.record_query(
            tenant_id=t, user_id=u, dataset_id=d,
            query_id="q-boom", request_id="r-boom",
            requested_epsilon=1.0, effective_epsilon=1.0,
            mechanism_events=[_laplace(0.5)],
            simulated=False,
        )
    assert out is None, "shadow must swallow and return None on internal error"
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("RDP shadow accounting failed" in r.getMessage() for r in warnings)


def test_shadow_does_not_touch_ledger() -> None:
    """Reserving / committing / rolling back is the ledger's job. The
    shadow accountant must never read or write it."""
    t, u, d = _fresh_scope("no-ledger")
    # Ledger state before:
    snap_before = ledger.get_snapshot(t, u)

    shadow_accountant.record_query(
        tenant_id=t, user_id=u, dataset_id=d,
        query_id="q-no-ledger", request_id="r-no-ledger",
        requested_epsilon=1.0, effective_epsilon=1.0,
        mechanism_events=[_laplace(0.5), _laplace(0.5)],
        simulated=False,
    )
    snap_after = ledger.get_snapshot(t, u)
    # Every field of the snapshot is identical — nothing charged.
    assert snap_before == snap_after


def test_unknown_mechanism_swallowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If a future mechanism sneaks in without a Gaussian/Exponential
    branch yet, we must fail LOUD inside the shadow layer only — never
    propagate to the caller. The sequential accountant keeps working."""
    bad_event = shadow_accountant.MechanismEvent(
        mechanism="gaussian",  # not yet supported in shadow
        sensitivity=1.0,
        epsilon=0.5,
    )
    t, u, d = _fresh_scope("unknown")
    with caplog.at_level(logging.WARNING, logger="app.dp.shadow"):
        out = shadow_accountant.record_query(
            tenant_id=t, user_id=u, dataset_id=d,
            query_id="q-bad", request_id="r-bad",
            requested_epsilon=1.0, effective_epsilon=1.0,
            mechanism_events=[bad_event],
            simulated=False,
        )
    assert out is None


# ─── Pipeline helper wiring ──────────────────────────────────────────────────


class _FakeAgg:
    def __init__(self, alias: str) -> None:
        self.alias = alias


class _FakeParsed:
    def __init__(self, aliases: list[str]) -> None:
        self.aggregations = [_FakeAgg(a) for a in aliases]


def test_pipeline_helper_builds_expected_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_emit_shadow_accounting`` must hand the shadow accountant exactly
    one suppression event plus one Laplace event per aggregation, with
    sensitivities drawn from ``sensitivity_map`` and ε_query / ε_test
    matching the pipeline split."""
    captured: dict = {}

    def _fake_record(**kwargs):  # noqa: ANN003
        captured.update(kwargs)
        return None

    monkeypatch.setattr(shadow_accountant, "record_query", _fake_record)

    parsed = _FakeParsed(["cnt", "sum_salary"])
    sensitivity_map = {"cnt": 1.0, "sum_salary": 185_000.0}

    # Set a request_id via the contextvar so the helper should forward it.
    request_context.set_request_id("ctx-req-42")

    pipeline._emit_shadow_accounting(
        parsed=parsed,  # type: ignore[arg-type]
        sensitivity_map=sensitivity_map,
        epsilon_query=0.5,
        epsilon_test=0.5,
        tenant_id="T", user_id="U", dataset_id="employees_demo",
        query_id="Q", requested_epsilon=1.0, effective_epsilon=1.0,
        simulated=False,
    )

    events = captured["mechanism_events"]
    # 1 suppression + 2 aggregations = 3
    assert len(events) == 3
    assert events[0].mechanism == "laplace"
    assert events[0].sensitivity == 1.0
    assert events[0].epsilon == 0.5
    assert {e.sensitivity for e in events[1:]} == {1.0, 185_000.0}
    assert all(e.epsilon == 0.5 for e in events[1:])
    assert captured["request_id"] == "ctx-req-42"
    assert captured["tenant_id"] == "T"
    assert captured["user_id"] == "U"
    assert captured["query_id"] == "Q"
    assert captured["simulated"] is False


def test_pipeline_helper_respects_simulated_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When called with ``simulated=True``, the helper still forwards to
    ``record_query`` (it's the shadow module's job to skip simulated runs,
    not the helper's). This keeps the policy in one place."""
    seen = {}

    def _fake_record(**kwargs):  # noqa: ANN003
        seen["simulated"] = kwargs["simulated"]

    monkeypatch.setattr(shadow_accountant, "record_query", _fake_record)
    parsed = _FakeParsed(["cnt"])
    pipeline._emit_shadow_accounting(
        parsed=parsed,  # type: ignore[arg-type]
        sensitivity_map={"cnt": 1.0},
        epsilon_query=0.5, epsilon_test=0.5,
        tenant_id="T", user_id="U", dataset_id="employees_demo",
        query_id="Q", requested_epsilon=1.0, effective_epsilon=1.0,
        simulated=True,
    )
    assert seen["simulated"] is True
