"""
Unit tests for the exponential mechanism (Phase 3e).

Scope:
  * ``exponential_quantile`` output is always in [lower, upper].
  * Validation: q ∈ (0, 1), ε > 0, lower < upper, non-empty sample.
  * Mechanism concentrates on the true quantile as ε grows (large-ε
    sanity check) and is approximately unbiased at the true median.
  * Determinism under a seeded RNG.
  * ``build_exponential_column_metadata`` reports:
      - mechanism = "exponential"
      - uncertainty_type = "range_bounded"
      - all three ci_half_widths equal (U−L)/2
      - sensitivity = 1.0, noise_dominates = False, SNR = 0.0
  * Laplace + Gaussian paths untouched (metadata regression guard).

All randomness is seeded for determinism.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from app.core.dp_engine.mechanisms import (
    build_exponential_column_metadata,
    build_gaussian_column_metadata_with_sensitivity,
    build_laplace_column_metadata_with_sensitivity,
    exponential_quantile,
    gaussian_mechanism,
    laplace_mechanism,
)


# ─── Output always in bounds ────────────────────────────────────────────────


def test_exponential_output_in_bounds_small_sample() -> None:
    rng = np.random.default_rng(0)
    sample = [10.0, 20.0, 30.0, 40.0, 50.0]
    for _ in range(200):
        out = exponential_quantile(sample, q=0.5, lower=0.0, upper=100.0,
                                   epsilon=1.0, rng=rng)
        assert 0.0 <= out <= 100.0


def test_exponential_output_in_bounds_large_sample() -> None:
    rng = np.random.default_rng(1)
    sample = rng.uniform(0.0, 100.0, size=500).tolist()
    for _ in range(50):
        out = exponential_quantile(sample, q=0.75, lower=0.0, upper=100.0,
                                   epsilon=2.0, rng=rng)
        assert 0.0 <= out <= 100.0


def test_exponential_output_clipped_when_data_exceeds_bounds() -> None:
    """Values outside [lower, upper] are clipped defensively; output
    still respects bounds."""
    rng = np.random.default_rng(2)
    sample = [-50.0, 0.0, 50.0, 1000.0, 500.0]  # deliberately unclipped
    for _ in range(50):
        out = exponential_quantile(sample, q=0.5, lower=0.0, upper=100.0,
                                   epsilon=1.0, rng=rng)
        assert 0.0 <= out <= 100.0


# ─── Validation ─────────────────────────────────────────────────────────────


def test_exponential_rejects_q_zero() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="q"):
        exponential_quantile([1.0, 2.0], q=0.0, lower=0.0, upper=10.0,
                             epsilon=1.0, rng=rng)


def test_exponential_rejects_q_one() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="q"):
        exponential_quantile([1.0, 2.0], q=1.0, lower=0.0, upper=10.0,
                             epsilon=1.0, rng=rng)


def test_exponential_rejects_q_negative() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="q"):
        exponential_quantile([1.0, 2.0], q=-0.1, lower=0.0, upper=10.0,
                             epsilon=1.0, rng=rng)


def test_exponential_rejects_q_above_one() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="q"):
        exponential_quantile([1.0, 2.0], q=1.5, lower=0.0, upper=10.0,
                             epsilon=1.0, rng=rng)


def test_exponential_rejects_nonpositive_epsilon() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="epsilon"):
        exponential_quantile([1.0, 2.0], q=0.5, lower=0.0, upper=10.0,
                             epsilon=0.0, rng=rng)


def test_exponential_rejects_negative_epsilon() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="epsilon"):
        exponential_quantile([1.0, 2.0], q=0.5, lower=0.0, upper=10.0,
                             epsilon=-1.0, rng=rng)


def test_exponential_rejects_lower_equal_upper() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="lower"):
        exponential_quantile([1.0, 2.0], q=0.5, lower=5.0, upper=5.0,
                             epsilon=1.0, rng=rng)


def test_exponential_rejects_lower_above_upper() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="lower"):
        exponential_quantile([1.0, 2.0], q=0.5, lower=10.0, upper=5.0,
                             epsilon=1.0, rng=rng)


def test_exponential_rejects_empty_sample() -> None:
    rng = np.random.default_rng(0)
    with pytest.raises(ValueError, match="non-empty"):
        exponential_quantile([], q=0.5, lower=0.0, upper=10.0,
                             epsilon=1.0, rng=rng)


# ─── Convergence / bias ─────────────────────────────────────────────────────


def test_exponential_approximates_median_at_large_epsilon() -> None:
    """Large ε → mechanism concentrates near the true median."""
    rng = np.random.default_rng(42)
    # Symmetric bimodal-ish sample; true median = 50.
    sample = list(np.linspace(0.0, 100.0, 1001))
    samples = np.array([
        exponential_quantile(sample, q=0.5, lower=0.0, upper=100.0,
                             epsilon=5.0, rng=rng)
        for _ in range(200)
    ])
    # With 1001 evenly-spaced points and ε=5, the mechanism heavily
    # favours the median interval. The mean estimate should be close to 50.
    assert abs(samples.mean() - 50.0) < 3.0


def test_exponential_shifts_with_quantile_target() -> None:
    """Estimates for q=0.1 vs q=0.9 are on opposite ends of the range."""
    rng = np.random.default_rng(7)
    sample = list(np.linspace(0.0, 100.0, 1001))
    low = [
        exponential_quantile(sample, q=0.1, lower=0.0, upper=100.0,
                             epsilon=3.0, rng=rng)
        for _ in range(100)
    ]
    high = [
        exponential_quantile(sample, q=0.9, lower=0.0, upper=100.0,
                             epsilon=3.0, rng=rng)
        for _ in range(100)
    ]
    assert np.mean(low) < 25.0
    assert np.mean(high) > 75.0


def test_exponential_large_epsilon_reduces_variance() -> None:
    """Bigger ε → tighter concentration of estimates."""
    sample = list(np.linspace(0.0, 100.0, 1001))
    rng = np.random.default_rng(0)
    spread_low = np.std([
        exponential_quantile(sample, q=0.5, lower=0.0, upper=100.0,
                             epsilon=0.5, rng=rng)
        for _ in range(300)
    ])
    rng = np.random.default_rng(0)
    spread_high = np.std([
        exponential_quantile(sample, q=0.5, lower=0.0, upper=100.0,
                             epsilon=5.0, rng=rng)
        for _ in range(300)
    ])
    assert spread_high < spread_low


# ─── Determinism ────────────────────────────────────────────────────────────


def test_exponential_deterministic_with_seed() -> None:
    sample = [5.0, 15.0, 25.0, 35.0, 45.0]
    rng1 = np.random.default_rng(123)
    rng2 = np.random.default_rng(123)
    r1 = exponential_quantile(sample, q=0.5, lower=0.0, upper=50.0,
                              epsilon=1.0, rng=rng1)
    r2 = exponential_quantile(sample, q=0.5, lower=0.0, upper=50.0,
                              epsilon=1.0, rng=rng2)
    assert r1 == r2


# ─── Column metadata ────────────────────────────────────────────────────────


def test_exponential_metadata_mechanism_string() -> None:
    meta = build_exponential_column_metadata(
        lower=0.0, upper=100.0, epsilon_query=1.0,
    )
    assert meta.mechanism == "exponential"


def test_exponential_metadata_uncertainty_type_range_bounded() -> None:
    meta = build_exponential_column_metadata(
        lower=0.0, upper=100.0, epsilon_query=1.0,
    )
    assert meta.uncertainty_type == "range_bounded"


def test_exponential_metadata_ci_widths_all_equal_half_span() -> None:
    """Phase 3e: all three CIs equal (U-L)/2 — honest worst-case bound."""
    meta = build_exponential_column_metadata(
        lower=10.0, upper=90.0, epsilon_query=2.0,
    )
    expected = (90.0 - 10.0) / 2.0
    assert meta.ci_half_width_68 == pytest.approx(expected)
    assert meta.ci_half_width_95 == pytest.approx(expected)
    assert meta.ci_half_width_99 == pytest.approx(expected)


def test_exponential_metadata_noise_scale_couples_to_epsilon() -> None:
    meta1 = build_exponential_column_metadata(
        lower=0.0, upper=100.0, epsilon_query=1.0,
    )
    meta2 = build_exponential_column_metadata(
        lower=0.0, upper=100.0, epsilon_query=2.0,
    )
    # noise_scale = (U-L) / ε, so doubling ε halves it.
    assert meta2.noise_scale == pytest.approx(meta1.noise_scale / 2.0)


def test_exponential_metadata_sensitivity_is_utility_sensitivity() -> None:
    meta = build_exponential_column_metadata(
        lower=0.0, upper=100.0, epsilon_query=1.0,
    )
    assert meta.sensitivity == 1.0


def test_exponential_metadata_snr_and_noise_dominates() -> None:
    meta = build_exponential_column_metadata(
        lower=0.0, upper=100.0, epsilon_query=1.0,
    )
    assert meta.signal_to_noise_ratio == 0.0
    assert meta.noise_dominates is False


# ─── Regression: Laplace / Gaussian metadata defaults unchanged ─────────────


def test_laplace_metadata_uncertainty_type_defaults_additive() -> None:
    meta = build_laplace_column_metadata_with_sensitivity(
        noise_scale=1.0, sensitivity=1.0, true_value=10.0,
    )
    assert meta.uncertainty_type == "additive"


def test_gaussian_metadata_uncertainty_type_defaults_additive() -> None:
    meta = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=1.0, sensitivity=1.0, true_value=10.0,
    )
    assert meta.uncertainty_type == "additive"


def test_laplace_mechanism_regression_phase3e() -> None:
    """Phase 3e must not change the Laplace noise_scale formula."""
    rng = np.random.default_rng(0)
    _, ns = laplace_mechanism(0.0, sensitivity=50.0, epsilon=1.0, rng=rng)
    assert ns == pytest.approx(50.0)


def test_gaussian_mechanism_regression_phase3e() -> None:
    """Phase 3e must not change the Gaussian σ formula."""
    rng = np.random.default_rng(0)
    _, sigma = gaussian_mechanism(0.0, sensitivity=1.0, epsilon=1.0,
                                  delta=1e-5, rng=rng)
    expected = math.sqrt(2.0 * math.log(1.25 / 1e-5)) / 1.0
    assert sigma == pytest.approx(expected)
