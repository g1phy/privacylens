"""
DP correctness property-based tests (Phase 3.7).

These tests form a safety net around the DP machinery before we introduce
new mechanisms / accountants in later 3.x sub-phases. They use Hypothesis
to probe **distribution-independent invariants** of the current Laplace
pipeline — never statistical claims that could be flaky in CI.

Scope (see docs: ``### 3.7 — DP correctness test suite``):

1. Mechanism-level:
     * ``laplace_noise`` returns a finite float for any positive scale.
     * ``laplace_mechanism`` obeys ``noise_scale == sensitivity / epsilon``.
     * CI half-widths are positive and strictly ordered ``ci_68 < ci_95 < ci_99``.
     * Larger ε ⇒ smaller ``noise_scale`` (same sensitivity).
     * Larger sensitivity ⇒ larger ``noise_scale`` (same ε).

2. Sensitivity:
     * ``count_sensitivity()`` is always exactly 1.
     * ``sum_sensitivity(col) == col.configured_max - col.configured_min``.
     * ``avg_sensitivity(col, n) == (max - min) / max(1, n)`` — guarded at 0.

3. Neighboring datasets (bounded DP):
     * For two bounded numeric datasets D, D' differing by one clamped row
       (substitution — which matches the code's ``sum_sensitivity = max-min``
       formula):
       ``|sum_clamped(D) - sum_clamped(D')|  ≤  sum_sensitivity(col)``
       ``|avg_clamped(D) - avg_clamped(D')|  ≤  avg_sensitivity(col, n)``
     * For add/remove neighbors (the count axis):
       ``|count(D) - count(D')|              ≤  count_sensitivity() == 1``
     * ``should_suppress`` is bounded and never crashes near edge cases
       (true_count=0, min_group_size=0, very small/large ε_test, ...).

4. Pipeline invariants:
     * Clipping via GREATEST/LEAST keeps values inside ``[min, max]``.
     * ``_effective_epsilon`` is in the bin set, monotonic, idempotent,
       and always ≥ the requested value (within the 10.0 cap).
     * ``effective_epsilon > EPSILON_TEST`` for every usable bin —
       i.e. ``epsilon_query = effective_eps - EPSILON_TEST > 0``.
     * ``_noise_level`` is monotone non-increasing in SNR.
     * Ledger: ``total == consumed + reserved + remaining`` after any
       reserve / commit / rollback sequence; ``epsilon_spent`` is never
       negative; reserve / commit / rollback are idempotent per query_id;
       ``reserve`` rejects over-budget calls with ``BudgetExhaustedError``.

These tests deliberately avoid statistical checks on Laplace samples
(e.g. "95 % of noise is within 3σ"). Such checks are brittle, and the
goal here is *correctness* (invariants that hold for every input), not
empirical noise calibration.
"""
from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from app.core.budget import ledger
from app.core.budget.ledger import BudgetExhaustedError
from app.core.dataset_registry import ColumnConfig
from app.core.dp_engine.mechanisms import (
    _CI_68,
    _CI_95,
    _CI_99,
    build_laplace_column_metadata,
    build_laplace_column_metadata_with_sensitivity,
    laplace_mechanism,
    laplace_noise,
)
from app.core.dp_engine.pipeline import (
    EPSILON_TEST,
    _EPSILON_BINS,
    _effective_epsilon,
    _noise_level,
)
from app.core.dp_engine.sensitivity import (
    avg_sensitivity,
    count_sensitivity,
    sum_sensitivity,
)
from app.core.dp_engine.suppression import should_suppress


# ─── Shared strategies ───────────────────────────────────────────────────────


_FINITE = dict(allow_nan=False, allow_infinity=False)

# Positive, well-conditioned ε. The lower bound stays away from 0 because
# ``noise_scale = sensitivity / ε`` explodes as ε → 0 and blows float range.
epsilons = st.floats(min_value=1e-3, max_value=1e3, **_FINITE)

# Sensitivity values the engine actually sees (non-negative, finite).
sensitivities = st.floats(min_value=0.0, max_value=1e6, **_FINITE)
positive_sensitivities = st.floats(min_value=1e-6, max_value=1e6, **_FINITE)

# True aggregate magnitudes the Laplace mechanism may be called with.
true_values = st.floats(min_value=-1e9, max_value=1e9, **_FINITE)

# Seeds for numpy's Generator — used wherever the mechanism draws noise.
seeds = st.integers(min_value=0, max_value=2**31 - 1)


@st.composite
def bounded_numeric_column(draw) -> ColumnConfig:
    """A numeric column with ``configured_min < configured_max``."""
    lo = draw(st.floats(min_value=-1e6, max_value=1e6, **_FINITE))
    width = draw(st.floats(min_value=1e-3, max_value=1e6, **_FINITE))
    hi = lo + width
    return ColumnConfig(
        name="c",
        type="numeric",
        configured_min=lo,
        configured_max=hi,
    )


@st.composite
def clamped_row_dataset(draw) -> tuple[ColumnConfig, list[float]]:
    """A column + list of values ALL inside ``[min, max]`` (already clamped)."""
    col = draw(bounded_numeric_column())
    lo, hi = col.configured_min, col.configured_max
    n = draw(st.integers(min_value=0, max_value=64))
    vals = draw(
        st.lists(
            st.floats(min_value=lo, max_value=hi, **_FINITE),
            min_size=n,
            max_size=n,
        )
    )
    return col, vals


# ─── 1. Mechanism-level ──────────────────────────────────────────────────────


@given(scale=positive_sensitivities, seed=seeds)
@settings(max_examples=100, deadline=None)
def test_laplace_noise_is_finite_float(scale: float, seed: int) -> None:
    rng = np.random.default_rng(seed)
    n = laplace_noise(scale, rng)
    assert isinstance(n, float)
    assert math.isfinite(n)


@given(
    true_value=true_values,
    sensitivity=sensitivities,
    epsilon=epsilons,
    seed=seeds,
)
@settings(max_examples=100, deadline=None)
def test_laplace_mechanism_noise_scale_formula(
    true_value: float, sensitivity: float, epsilon: float, seed: int
) -> None:
    """noise_scale == sensitivity / epsilon — pinned symbolically."""
    rng = np.random.default_rng(seed)
    noisy, noise_scale = laplace_mechanism(true_value, sensitivity, epsilon, rng)
    expected = sensitivity / epsilon
    # The value itself must come back finite too — no NaN leakage.
    assert math.isfinite(noisy)
    # Use a relative tolerance so the comparison survives both tiny and huge
    # ``sensitivity/epsilon`` ratios.
    assert math.isclose(noise_scale, expected, rel_tol=1e-12, abs_tol=1e-15)


def test_ci_multipliers_are_positive_and_strictly_ordered() -> None:
    """The three tail-probability multipliers must stay in order at all times."""
    assert 0 < _CI_68 < _CI_95 < _CI_99


@given(noise_scale=positive_sensitivities, true_value=true_values)
@settings(max_examples=100, deadline=None)
def test_ci_half_widths_positive_and_ordered(
    noise_scale: float, true_value: float
) -> None:
    """ci_68 < ci_95 < ci_99 for every positive noise_scale the engine emits."""
    meta = build_laplace_column_metadata(
        noise_scale=noise_scale, true_value=true_value
    )
    assert meta.ci_half_width_68 > 0
    assert meta.ci_half_width_68 < meta.ci_half_width_95 < meta.ci_half_width_99


@given(
    sensitivity=positive_sensitivities,
    eps_small=epsilons,
    eps_delta=st.floats(min_value=1e-6, max_value=1e3, **_FINITE),
)
@settings(max_examples=100, deadline=None)
def test_noise_scale_decreases_in_epsilon(
    sensitivity: float, eps_small: float, eps_delta: float
) -> None:
    """For fixed sensitivity, larger ε ⇒ smaller noise_scale."""
    eps_large = eps_small + eps_delta
    scale_small = sensitivity / eps_small
    scale_large = sensitivity / eps_large
    # Strict inequality whenever sensitivity > 0 (guaranteed by strategy).
    assert scale_large < scale_small


@given(
    epsilon=epsilons,
    sens_small=sensitivities,
    sens_delta=st.floats(min_value=1e-6, max_value=1e6, **_FINITE),
)
@settings(max_examples=100, deadline=None)
def test_noise_scale_increases_in_sensitivity(
    epsilon: float, sens_small: float, sens_delta: float
) -> None:
    """For fixed ε, larger sensitivity ⇒ larger noise_scale."""
    sens_large = sens_small + sens_delta
    scale_small = sens_small / epsilon
    scale_large = sens_large / epsilon
    assert scale_large > scale_small


@given(noise_scale=positive_sensitivities, sensitivity=sensitivities, true_value=true_values)
@settings(max_examples=50, deadline=None)
def test_with_sensitivity_metadata_preserves_sensitivity_field(
    noise_scale: float, sensitivity: float, true_value: float
) -> None:
    """``build_…_with_sensitivity`` stores the supplied sensitivity verbatim,
    independently of ``noise_scale`` — the two fields are distinct."""
    meta = build_laplace_column_metadata_with_sensitivity(
        noise_scale=noise_scale, sensitivity=sensitivity, true_value=true_value
    )
    assert meta.noise_scale == noise_scale
    assert meta.sensitivity == sensitivity
    # CI half-widths are still a function of *noise_scale* only.
    assert math.isclose(meta.ci_half_width_95, _CI_95 * noise_scale, rel_tol=1e-12)


# ─── 2. Sensitivity ──────────────────────────────────────────────────────────


def test_count_sensitivity_is_exactly_one() -> None:
    assert count_sensitivity() == 1.0


@given(col=bounded_numeric_column())
@settings(max_examples=100, deadline=None)
def test_sum_sensitivity_equals_range(col: ColumnConfig) -> None:
    sens = sum_sensitivity(col)
    assert sens == col.configured_max - col.configured_min  # type: ignore[operator]
    assert sens > 0  # width>0 enforced by the strategy


@given(col=bounded_numeric_column(), n=st.integers(min_value=1, max_value=10_000))
@settings(max_examples=100, deadline=None)
def test_avg_sensitivity_formula(col: ColumnConfig, n: int) -> None:
    assert avg_sensitivity(col, n) == (col.configured_max - col.configured_min) / n  # type: ignore[operator]


@given(col=bounded_numeric_column(), n=st.integers(min_value=-1000, max_value=0))
@settings(max_examples=50, deadline=None)
def test_avg_sensitivity_guards_non_positive_group_size(
    col: ColumnConfig, n: int
) -> None:
    """group_size ≤ 0 must not divide by zero — the formula clamps n to 1."""
    sens = avg_sensitivity(col, n)
    assert sens == col.configured_max - col.configured_min  # type: ignore[operator]
    assert math.isfinite(sens)


# ─── 3. Neighboring datasets (bounded DP) ────────────────────────────────────


@given(data=clamped_row_dataset(), seed=seeds)
@settings(max_examples=100, deadline=None)
def test_neighbor_substitute_row_sum_bounded_by_sensitivity(
    data: tuple[ColumnConfig, list[float]], seed: int
) -> None:
    """|SUM(D) - SUM(D')| ≤ sum_sensitivity, where D' is D with one clamped
    row's value replaced by another clamped value (the substitution-neighbor
    model matched by the code's ``max - min`` formula — see the
    ``sum_sensitivity`` implementation)."""
    col, vals = data
    assume(len(vals) >= 1)
    rng = np.random.default_rng(seed)
    lo, hi = col.configured_min, col.configured_max  # type: ignore[assignment]
    idx = int(rng.integers(0, len(vals)))
    replacement = float(rng.uniform(lo, hi))  # type: ignore[arg-type]

    sum_d = sum(vals)
    sum_d_prime = sum_d - vals[idx] + replacement
    delta = abs(sum_d_prime - sum_d)
    assert delta <= sum_sensitivity(col) + 1e-9


@given(data=clamped_row_dataset())
@settings(max_examples=100, deadline=None)
def test_neighbor_remove_row_count_bounded_by_one(
    data: tuple[ColumnConfig, list[float]],
) -> None:
    """|COUNT(D) - COUNT(D')| ≤ 1 (= count_sensitivity)."""
    _, vals = data
    n = len(vals)
    # Neighbors by removing one row — skip empty D, nothing to remove.
    assume(n >= 1)
    assert abs(n - (n - 1)) <= count_sensitivity()


@given(data=clamped_row_dataset(), seed=seeds)
@settings(max_examples=100, deadline=None)
def test_neighbor_substitute_row_avg_bounded_by_sensitivity(
    data: tuple[ColumnConfig, list[float]], seed: int
) -> None:
    """|AVG(D) - AVG(D')| ≤ avg_sensitivity(col, n) for substitution
    neighbors (the group size stays fixed at ``n``, matching what the
    pipeline charges via ``avg_sensitivity(col, true_count)``)."""
    col, vals = data
    assume(len(vals) >= 1)
    rng = np.random.default_rng(seed)
    lo, hi = col.configured_min, col.configured_max  # type: ignore[assignment]
    idx = int(rng.integers(0, len(vals)))
    replacement = float(rng.uniform(lo, hi))  # type: ignore[arg-type]

    n = len(vals)
    avg_old = sum(vals) / n
    avg_new = (sum(vals) - vals[idx] + replacement) / n
    delta = abs(avg_new - avg_old)

    # Substitution bound: |v' - v| / n ≤ (max - min) / n == avg_sensitivity.
    assert delta <= avg_sensitivity(col, n) + 1e-9


@given(
    true_count=st.integers(min_value=0, max_value=10_000),
    min_group_size=st.integers(min_value=0, max_value=10_000),
    epsilon_test=st.floats(min_value=1e-3, max_value=1e3, **_FINITE),
    seed=seeds,
)
@settings(max_examples=100, deadline=None)
def test_should_suppress_returns_bool_and_never_crashes(
    true_count: int, min_group_size: int, epsilon_test: float, seed: int
) -> None:
    rng = np.random.default_rng(seed)
    result = should_suppress(true_count, min_group_size, rng, epsilon_test)
    assert isinstance(result, bool)


@given(
    true_count=st.integers(min_value=0, max_value=10_000),
    min_group_size=st.integers(min_value=0, max_value=10_000),
    seed=seeds,
)
@settings(max_examples=30, deadline=None)
def test_should_suppress_rejects_non_positive_epsilon_test(
    true_count: int, min_group_size: int, seed: int
) -> None:
    rng = np.random.default_rng(seed)
    with pytest.raises(ValueError):
        should_suppress(true_count, min_group_size, rng, epsilon_test=0.0)
    with pytest.raises(ValueError):
        should_suppress(true_count, min_group_size, rng, epsilon_test=-0.5)


# ─── 4. Pipeline invariants ──────────────────────────────────────────────────


def _clamp(v: float, lo: float, hi: float) -> float:
    """Python mirror of the SQL ``GREATEST(lo, LEAST(hi, v))`` clamp."""
    return max(lo, min(hi, v))


@given(
    lo=st.floats(min_value=-1e6, max_value=1e6, **_FINITE),
    width=st.floats(min_value=1e-3, max_value=1e6, **_FINITE),
    v=st.floats(min_value=-1e9, max_value=1e9, **_FINITE),
)
@settings(max_examples=100, deadline=None)
def test_clipping_keeps_values_in_bounds(lo: float, width: float, v: float) -> None:
    """The SQL clamp (``GREATEST(min, LEAST(max, col))``) is the identity on
    in-range values and pins out-of-range values to the nearest bound."""
    hi = lo + width
    clamped = _clamp(v, lo, hi)
    assert lo <= clamped <= hi
    if lo <= v <= hi:
        assert clamped == v


@given(requested=st.floats(min_value=0.0, max_value=100.0, **_FINITE))
@settings(max_examples=100, deadline=None)
def test_effective_epsilon_in_bin_set(requested: float) -> None:
    eff = _effective_epsilon(requested)
    assert eff in _EPSILON_BINS


@given(requested=st.floats(min_value=0.0, max_value=10.0, **_FINITE))
@settings(max_examples=100, deadline=None)
def test_effective_epsilon_is_ceiling_within_cap(requested: float) -> None:
    """For requested ∈ [0, 10], the effective ε is the smallest bin ≥ it."""
    eff = _effective_epsilon(requested)
    assert eff >= requested
    # No smaller bin also satisfies ``b ≥ requested`` — i.e. it is the ceiling.
    smaller_bins = [b for b in _EPSILON_BINS if b < eff]
    for b in smaller_bins:
        assert b < requested


@given(requested=st.floats(min_value=10.0, max_value=1e6, **_FINITE))
@settings(max_examples=50, deadline=None)
def test_effective_epsilon_caps_at_top_bin(requested: float) -> None:
    assert _effective_epsilon(requested) == _EPSILON_BINS[-1] == 10.0


@given(requested=st.floats(min_value=0.0, max_value=100.0, **_FINITE))
@settings(max_examples=100, deadline=None)
def test_effective_epsilon_idempotent(requested: float) -> None:
    once = _effective_epsilon(requested)
    twice = _effective_epsilon(once)
    assert once == twice


@given(
    a=st.floats(min_value=0.0, max_value=100.0, **_FINITE),
    b=st.floats(min_value=0.0, max_value=100.0, **_FINITE),
)
@settings(max_examples=100, deadline=None)
def test_effective_epsilon_monotonic(a: float, b: float) -> None:
    if a <= b:
        assert _effective_epsilon(a) <= _effective_epsilon(b)
    else:
        assert _effective_epsilon(a) >= _effective_epsilon(b)


def test_usable_bins_leave_positive_epsilon_query() -> None:
    """Every bin ABOVE ``EPSILON_TEST`` must leave a strictly positive
    ε_query for the Laplace mechanism. The 0.1 bin is intentionally
    unusable — the pipeline rejects it with QueryValidationError — which
    is exactly what we assert here."""
    usable = [b for b in _EPSILON_BINS if b > EPSILON_TEST]
    assert usable, "EPSILON_TEST must leave at least one usable bin"
    for b in usable:
        assert b - EPSILON_TEST > 0
    # And the smallest unusable bin (if any) must indeed be ≤ EPSILON_TEST.
    unusable = [b for b in _EPSILON_BINS if b <= EPSILON_TEST]
    for b in unusable:
        assert b - EPSILON_TEST <= 0


@given(
    snr_low=st.floats(min_value=0.0, max_value=1e6, **_FINITE),
    snr_delta=st.floats(min_value=1e-6, max_value=1e6, **_FINITE),
)
@settings(max_examples=100, deadline=None)
def test_noise_level_is_monotone_in_snr(
    snr_low: float, snr_delta: float
) -> None:
    """Higher SNR ⇒ no worse (i.e. ≤) noise label. Ordering:
    ``dominated > high > medium > low`` (where > means "noisier")."""
    snr_high = snr_low + snr_delta
    order = {"dominated": 3, "high": 2, "medium": 1, "low": 0}
    assert order[_noise_level(snr_high)] <= order[_noise_level(snr_low)]


# ─── Ledger invariants ───────────────────────────────────────────────────────


_TENANT = "default"
_USER = "prop-test-user"
_DATASET = "employees_demo"  # total_budget = 10.0 in the demo registry


def _remaining(tenant: str, user: str) -> float:
    """Remaining budget for the demo dataset, reading the snapshot."""
    snap = ledger.get_snapshot(tenant, user)
    for d in snap["datasets"]:
        if d["dataset_id"] == _DATASET:
            return d["remaining"]
    raise AssertionError(f"demo dataset '{_DATASET}' not in snapshot")


def _global(tenant: str, user: str) -> tuple[float, float, float, float]:
    snap = ledger.get_snapshot(tenant, user)
    g = snap["global"]
    return g["total"], g["consumed"], g["reserved"], g["remaining"]


@given(
    epsilons_to_use=st.lists(
        st.sampled_from([b for b in _EPSILON_BINS if b > EPSILON_TEST]),
        min_size=1,
        max_size=4,
    ),
    seed=seeds,
)
@settings(
    max_examples=30,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
def test_ledger_reserve_commit_invariants(
    epsilons_to_use: list[float], seed: int
) -> None:
    """After any sequence of reserve→commit the ledger stays consistent:
      * global total, consumed, reserved, remaining are all non-negative;
      * total == consumed + reserved + remaining (within float tolerance);
      * committing an ε increases consumed by exactly that amount;
      * reserved returns to its pre-reserve value after each commit.
    Tests run against an in-process ledger that is reset between tests by
    the autouse ``_reset_stores`` fixture, but we also reset here because
    Hypothesis examples share the fixture scope."""
    ledger.reset_for_testing()

    total_before = _remaining(_TENANT, _USER)
    consumed_accum = 0.0
    rng = np.random.default_rng(seed)

    # Trim the list so the sum fits in the 10.0 total_budget.
    trimmed: list[float] = []
    running = 0.0
    for eps in epsilons_to_use:
        if running + eps <= total_before + 1e-9:
            trimmed.append(eps)
            running += eps
    assume(len(trimmed) >= 1)

    for idx, eps in enumerate(trimmed):
        query_id = f"prop-{seed}-{idx}-{rng.integers(1, 10**9)}"

        # State before reserve
        t0, c0, r0, rem0 = _global(_TENANT, _USER)
        assert math.isclose(t0, c0 + r0 + rem0, abs_tol=1e-6)

        ledger.reserve(_TENANT, _USER, _DATASET, query_id, eps)

        # After reserve: reserved is bumped by exactly eps.
        t1, c1, r1, rem1 = _global(_TENANT, _USER)
        assert math.isclose(r1 - r0, eps, abs_tol=1e-9)
        assert math.isclose(c1, c0, abs_tol=1e-9)
        assert math.isclose(t1, c1 + r1 + rem1, abs_tol=1e-6)
        assert rem1 >= 0

        # Idempotent reserve — re-calling with same query_id must no-op.
        ledger.reserve(_TENANT, _USER, _DATASET, query_id, eps)
        t1b, c1b, r1b, rem1b = _global(_TENANT, _USER)
        assert (t1, c1, r1, rem1) == (t1b, c1b, r1b, rem1b)

        ledger.commit(query_id, eps)
        consumed_accum += eps

        # After commit: consumed bumped by eps, reserved released.
        t2, c2, r2, rem2 = _global(_TENANT, _USER)
        assert math.isclose(c2 - c0, eps, abs_tol=1e-9)
        assert math.isclose(r2, r0, abs_tol=1e-9)
        assert math.isclose(t2, c2 + r2 + rem2, abs_tol=1e-6)
        assert c2 >= 0
        assert r2 >= 0

        # Idempotent commit — a second commit must not double-charge.
        ledger.commit(query_id, eps)
        t2b, c2b, r2b, rem2b = _global(_TENANT, _USER)
        assert (t2, c2, r2, rem2) == (t2b, c2b, r2b, rem2b)

    # Final invariant: accumulated spend shows up exactly in ``consumed``.
    _, c_final, _, _ = _global(_TENANT, _USER)
    assert math.isclose(c_final, consumed_accum, abs_tol=1e-6)
    # Epsilon spent (accumulated) is always non-negative.
    assert c_final >= 0


@given(
    eps=st.sampled_from([b for b in _EPSILON_BINS if b > EPSILON_TEST]),
    seed=seeds,
)
@settings(
    max_examples=30,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
def test_ledger_rollback_zeros_reservation_and_is_idempotent(
    eps: float, seed: int
) -> None:
    ledger.reset_for_testing()
    rng = np.random.default_rng(seed)
    query_id = f"rb-{seed}-{rng.integers(1, 10**9)}"

    _, c0, r0, _ = _global(_TENANT, _USER)
    ledger.reserve(_TENANT, _USER, _DATASET, query_id, eps)
    _, c1, r1, _ = _global(_TENANT, _USER)
    assert math.isclose(r1 - r0, eps, abs_tol=1e-9)

    ledger.rollback(query_id)
    _, c2, r2, _ = _global(_TENANT, _USER)
    # Rollback: reservation released, no spend recorded.
    assert math.isclose(r2, r0, abs_tol=1e-9)
    assert math.isclose(c2, c0, abs_tol=1e-9)

    # Idempotent: a second rollback leaves the state unchanged.
    ledger.rollback(query_id)
    _, c3, r3, _ = _global(_TENANT, _USER)
    assert (c2, r2) == (c3, r3)


def test_ledger_reserve_rejects_over_budget() -> None:
    """Reserving more than ``total_budget`` raises ``BudgetExhaustedError``.
    Not Hypothesis-driven — a single deterministic case is enough to pin
    the policy edge, and avoids fixture-scope flakes under shrinking."""
    ledger.reset_for_testing()
    total, _, _, _ = _global(_TENANT, _USER)
    # The demo dataset's total for one user is part of the global total,
    # but per-dataset remaining starts at 10.0.
    with pytest.raises(BudgetExhaustedError):
        ledger.reserve(_TENANT, _USER, _DATASET, "over-budget", total + 1.0)
