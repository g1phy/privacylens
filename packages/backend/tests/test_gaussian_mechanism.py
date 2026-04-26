"""
Unit tests for the Gaussian mechanism (Phase 3d).

Scope:
  * σ formula: σ = Δ · sqrt(2·ln(1.25/δ)) / ε
  * CI half-widths scale by the standard-normal z-values 1.0 / 1.96 / 2.576
  * Scaling behavior: larger ε → smaller σ; larger δ → smaller σ
  * Determinism under a seeded RNG
  * Validation of positive ε, sensitivity, and δ ∈ (0, 1)
  * Laplace regression — existing Laplace tests are not changed; this
    file asserts Laplace and Gaussian metadata remain independent.

All randomness is seeded for determinism.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from app.core.dp_engine.mechanisms import (
    _CI_68,
    _CI_95,
    _CI_99,
    _Z_68,
    _Z_95,
    _Z_99,
    build_gaussian_column_metadata_with_sensitivity,
    build_laplace_column_metadata_with_sensitivity,
    gaussian_mechanism,
    gaussian_noise,
    gaussian_sigma,
    laplace_mechanism,
)


# ─── Z-value constants ───────────────────────────────────────────────────────


def test_z_values_pinned() -> None:
    """CI z-values match the brief exactly: 1.0 / 1.96 / 2.576."""
    assert _Z_68 == 1.0
    assert _Z_95 == 1.96
    assert _Z_99 == 2.576


def test_z_values_distinct_from_laplace_multipliers() -> None:
    """Gaussian z-values must not equal Laplace -ln(tail) multipliers."""
    assert _Z_68 != _CI_68
    assert _Z_95 != _CI_95
    assert _Z_99 != _CI_99


# ─── σ formula ──────────────────────────────────────────────────────────────


def test_gaussian_sigma_formula_unit_sensitivity() -> None:
    """σ = sqrt(2·ln(1.25/δ))/ε when Δ = 1."""
    eps, delta = 1.0, 1e-5
    expected = math.sqrt(2.0 * math.log(1.25 / delta)) / eps
    assert gaussian_sigma(1.0, eps, delta) == pytest.approx(expected)


def test_gaussian_sigma_formula_arbitrary_sensitivity() -> None:
    """σ scales linearly in Δ."""
    delta = 1e-6
    eps = 2.0
    sigma_unit = gaussian_sigma(1.0, eps, delta)
    sigma_big = gaussian_sigma(185_000.0, eps, delta)
    assert sigma_big == pytest.approx(185_000.0 * sigma_unit)


def test_gaussian_sigma_shrinks_with_larger_epsilon() -> None:
    """σ ∝ 1/ε."""
    delta = 1e-6
    s1 = gaussian_sigma(1.0, epsilon=0.5, delta=delta)
    s2 = gaussian_sigma(1.0, epsilon=1.0, delta=delta)
    s3 = gaussian_sigma(1.0, epsilon=2.0, delta=delta)
    assert s1 > s2 > s3
    assert s1 == pytest.approx(2.0 * s2)
    assert s2 == pytest.approx(2.0 * s3)


def test_gaussian_sigma_shrinks_with_larger_delta() -> None:
    """σ decreases monotonically as δ grows (smaller privacy demand)."""
    eps = 1.0
    s_tiny = gaussian_sigma(1.0, eps, delta=1e-9)
    s_small = gaussian_sigma(1.0, eps, delta=1e-6)
    s_big = gaussian_sigma(1.0, eps, delta=1e-3)
    assert s_tiny > s_small > s_big


# ─── Validation ──────────────────────────────────────────────────────────────


def test_gaussian_sigma_rejects_zero_sensitivity() -> None:
    with pytest.raises(ValueError, match="sensitivity"):
        gaussian_sigma(0.0, 1.0, 1e-6)


def test_gaussian_sigma_rejects_negative_epsilon() -> None:
    with pytest.raises(ValueError, match="epsilon"):
        gaussian_sigma(1.0, -0.5, 1e-6)


def test_gaussian_sigma_rejects_zero_delta() -> None:
    with pytest.raises(ValueError, match="delta"):
        gaussian_sigma(1.0, 1.0, 0.0)


def test_gaussian_sigma_rejects_unit_delta() -> None:
    with pytest.raises(ValueError, match="delta"):
        gaussian_sigma(1.0, 1.0, 1.0)


def test_gaussian_sigma_rejects_negative_delta() -> None:
    with pytest.raises(ValueError, match="delta"):
        gaussian_sigma(1.0, 1.0, -1e-6)


# ─── Mechanism behaviour ─────────────────────────────────────────────────────


def test_gaussian_mechanism_returns_sigma() -> None:
    """The sigma returned by gaussian_mechanism matches gaussian_sigma."""
    rng = np.random.default_rng(0)
    _, sigma = gaussian_mechanism(100.0, 10.0, 1.0, 1e-5, rng)
    assert sigma == pytest.approx(gaussian_sigma(10.0, 1.0, 1e-5))


def test_gaussian_mechanism_deterministic_with_seed() -> None:
    rng = np.random.default_rng(42)
    v1, _ = gaussian_mechanism(100.0, 10.0, 1.0, 1e-6, rng)
    rng = np.random.default_rng(42)
    v2, _ = gaussian_mechanism(100.0, 10.0, 1.0, 1e-6, rng)
    assert v1 == v2


def test_gaussian_noise_mean_near_zero() -> None:
    """Large number of draws: empirical mean close to zero."""
    rng = np.random.default_rng(0)
    samples = [gaussian_noise(scale=1.0, rng=rng) for _ in range(20_000)]
    assert abs(sum(samples) / len(samples)) < 0.03


def test_gaussian_noise_std_matches_scale() -> None:
    """Empirical std ≈ requested σ within 2 %."""
    rng = np.random.default_rng(1)
    samples = np.array([gaussian_noise(scale=3.0, rng=rng) for _ in range(20_000)])
    empirical = float(samples.std())
    assert abs(empirical - 3.0) < 0.06


# ─── Column metadata — CI widths ─────────────────────────────────────────────


def test_gaussian_metadata_ci_widths_use_z_values() -> None:
    """Gaussian CI half-widths equal z × σ (not Laplace multipliers)."""
    sigma = 4.0
    meta = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=sigma, sensitivity=1.0, true_value=100.0,
    )
    assert meta.ci_half_width_68 == pytest.approx(_Z_68 * sigma)
    assert meta.ci_half_width_95 == pytest.approx(_Z_95 * sigma)
    assert meta.ci_half_width_99 == pytest.approx(_Z_99 * sigma)


def test_gaussian_metadata_ci_widths_ordered() -> None:
    meta = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=2.0, sensitivity=1.0, true_value=50.0,
    )
    assert meta.ci_half_width_68 < meta.ci_half_width_95 < meta.ci_half_width_99


def test_gaussian_metadata_mechanism_string_is_gaussian() -> None:
    meta = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=1.0, sensitivity=1.0, true_value=10.0,
    )
    assert meta.mechanism == "gaussian"


def test_gaussian_and_laplace_widths_differ_for_same_scale() -> None:
    """At identical noise_scale, Gaussian 95 % < Laplace 95 % (z=1.96 < 2.996)."""
    scale = 5.0
    g = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=scale, sensitivity=1.0, true_value=100.0,
    )
    l = build_laplace_column_metadata_with_sensitivity(
        noise_scale=scale, sensitivity=1.0, true_value=100.0,
    )
    assert g.ci_half_width_95 < l.ci_half_width_95


def test_gaussian_metadata_noise_dominates_false() -> None:
    meta = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=1.0, sensitivity=1.0, true_value=1000.0,
    )
    assert meta.noise_dominates is False


def test_gaussian_metadata_noise_dominates_true() -> None:
    meta = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=200.0, sensitivity=1.0, true_value=50.0,
    )
    assert meta.noise_dominates is True


def test_gaussian_metadata_snr_formula() -> None:
    meta = build_gaussian_column_metadata_with_sensitivity(
        noise_scale=10.0, sensitivity=1.0, true_value=100.0,
    )
    assert meta.signal_to_noise_ratio == pytest.approx(10.0)


# ─── Laplace regression — still untouched ────────────────────────────────────


def test_laplace_mechanism_noise_scale_regression() -> None:
    """Laplace noise_scale continues to equal Δ/ε — Phase 3d must NOT
    alter the Laplace path."""
    rng = np.random.default_rng(0)
    _, ns = laplace_mechanism(0.0, 185_000.0, 1.0, rng)
    assert ns == pytest.approx(185_000.0)


def test_laplace_metadata_uses_ln_multipliers_regression() -> None:
    """Laplace CI widths still come from -ln(tail), not standard-normal z."""
    meta = build_laplace_column_metadata_with_sensitivity(
        noise_scale=2.0, sensitivity=1.0, true_value=10.0,
    )
    assert meta.ci_half_width_95 == pytest.approx(_CI_95 * 2.0)
    assert meta.mechanism == "laplace"
