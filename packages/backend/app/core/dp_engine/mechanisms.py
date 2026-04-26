"""
Laplace, Gaussian, and exponential mechanisms and noise metadata.

Laplace CI half-width multipliers (derived from -ln(tail probability)):
  68 % CI:  -ln(0.32) ≈ 1.139   → ci_half_width_68 = 1.139 × noise_scale
  95 % CI:  -ln(0.05) ≈ 2.996   → ci_half_width_95 = 2.996 × noise_scale
  99 % CI:  -ln(0.01) ≈ 4.605   → ci_half_width_99 = 4.605 × noise_scale

For a Laplace(0, b) variable X:
  P(|X| ≤ t) = 1 − exp(−t/b)
  So P(|X| > t) = exp(−t/b)
  Setting exp(−t/b) = alpha gives t = −b·ln(alpha).

Gaussian CI half-width z-values (standard normal):
  68 % CI:  z = 1.0     → ci_half_width_68 = 1.0   × σ
  95 % CI:  z = 1.96    → ci_half_width_95 = 1.96  × σ
  99 % CI:  z = 2.576   → ci_half_width_99 = 2.576 × σ

Gaussian noise scale σ for (ε, δ)-DP with L2 sensitivity Δ:
  σ = Δ · sqrt(2 · ln(1.25 / δ)) / ε

Exponential mechanism (Phase 3e) — used for quantile / median on bounded
numeric data. Unlike Laplace / Gaussian, the exponential mechanism does
not inject additive noise into a scalar; it samples an output interval
with probability proportional to exp(ε·u/(2Δu)) where u(·) is a utility
function and Δu its sensitivity. The returned value is guaranteed to lie
in the configured bounds [lower, upper], so the appropriate uncertainty
report is a range bound rather than an additive CI. See
``exponential_quantile`` below and the ``uncertainty_type`` field on
``ColumnNoiseMetadata``.
"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np

from app.models.schemas import ColumnNoiseMetadata

# Laplace CI multipliers
_CI_68 = -math.log(0.32)   # ≈ 1.13943
_CI_95 = -math.log(0.05)   # ≈ 2.99573
_CI_99 = -math.log(0.01)   # ≈ 4.60517

# Gaussian CI z-values
_Z_68 = 1.0
_Z_95 = 1.96
_Z_99 = 2.576


def laplace_noise(scale: float, rng: np.random.Generator) -> float:
    """Draw one sample from Laplace(0, scale)."""
    return float(rng.laplace(loc=0.0, scale=scale))


def laplace_mechanism(
    true_value: float,
    sensitivity: float,
    epsilon: float,
    rng: np.random.Generator,
) -> tuple[float, float]:
    """Apply the Laplace mechanism.

    Returns (noisy_value, noise_scale).
    """
    noise_scale = sensitivity / epsilon
    noisy = true_value + laplace_noise(noise_scale, rng)
    return noisy, noise_scale


def build_laplace_column_metadata(
    noise_scale: float,
    true_value: float,
    sensitivity: float | None = None,
) -> ColumnNoiseMetadata:
    """Construct ColumnNoiseMetadata for a Laplace-noised column.

    ``noise_scale`` here is the Laplace scale parameter ``b`` — the noise
    drawn from ``Laplace(0, b)``. CI half-widths are ``z * b`` where
    ``z`` is the Laplace quantile (NOT the normal z-score): ``1.0934``
    (68%), ``2.9957`` (95%), ``4.6052`` (99%). Verified independently
    by ``tests/test_dp_correctness``.

    Phase 3-stab C6: when ``sensitivity`` is omitted we label the
    metadata's ``sensitivity`` field with the scale itself to preserve
    legacy behaviour (the field is only meaningful when the caller
    actually knows Δf). Prefer
    :func:`build_laplace_column_metadata_with_sensitivity` in production
    — the pipeline already does, and the scale-only variant stays for
    test shims that don't have a true sensitivity to hand.
    """
    abs_val = abs(true_value)
    snr = abs_val / noise_scale if noise_scale > 0 else float("inf")
    return ColumnNoiseMetadata(
        noise_scale=noise_scale,
        sensitivity=noise_scale if sensitivity is None else sensitivity,
        mechanism="laplace",
        ci_half_width_68=_CI_68 * noise_scale,
        ci_half_width_95=_CI_95 * noise_scale,
        ci_half_width_99=_CI_99 * noise_scale,
        signal_to_noise_ratio=snr,
        noise_dominates=(noise_scale >= abs_val),
    )


def build_laplace_column_metadata_with_sensitivity(
    noise_scale: float,
    sensitivity: float,
    true_value: float,
) -> ColumnNoiseMetadata:
    """Like build_laplace_column_metadata but stores the actual sensitivity."""
    abs_val = abs(true_value)
    snr = abs_val / noise_scale if noise_scale > 0 else float("inf")
    return ColumnNoiseMetadata(
        noise_scale=noise_scale,
        sensitivity=sensitivity,
        mechanism="laplace",
        ci_half_width_68=_CI_68 * noise_scale,
        ci_half_width_95=_CI_95 * noise_scale,
        ci_half_width_99=_CI_99 * noise_scale,
        signal_to_noise_ratio=snr,
        noise_dominates=(noise_scale >= abs_val),
    )


def gaussian_sigma(sensitivity: float, epsilon: float, delta: float) -> float:
    """Analytic Gaussian σ for (ε, δ)-DP: σ = Δ·sqrt(2·ln(1.25/δ))/ε.

    This is the classical (non-optimal) Gaussian bound; valid when ε ≤ 1 in
    the strict sense but widely used in practice and adequate here because
    the authoritative RDP accountant re-derives tight composition from the
    same noise multiplier.
    """
    if sensitivity <= 0:
        raise ValueError(f"sensitivity must be > 0, got {sensitivity}")
    if epsilon <= 0:
        raise ValueError(f"epsilon must be > 0, got {epsilon}")
    if not (0.0 < delta < 1.0):
        raise ValueError(f"delta must be in (0, 1), got {delta}")
    return sensitivity * math.sqrt(2.0 * math.log(1.25 / delta)) / epsilon


def gaussian_noise(scale: float, rng: np.random.Generator) -> float:
    """Draw one sample from N(0, scale²)."""
    return float(rng.normal(loc=0.0, scale=scale))


def gaussian_mechanism(
    true_value: float,
    sensitivity: float,
    epsilon: float,
    delta: float,
    rng: np.random.Generator,
) -> tuple[float, float]:
    """Apply the Gaussian mechanism for (ε, δ)-DP.

    Returns (noisy_value, sigma).
    """
    sigma = gaussian_sigma(sensitivity, epsilon, delta)
    noisy = true_value + gaussian_noise(sigma, rng)
    return noisy, sigma


def build_gaussian_column_metadata_with_sensitivity(
    noise_scale: float,
    sensitivity: float,
    true_value: float,
) -> ColumnNoiseMetadata:
    """Construct ColumnNoiseMetadata for a Gaussian-noised column.

    noise_scale here is σ (standard deviation). CI half-widths use the
    standard-normal z-values 1.0 / 1.96 / 2.576.
    """
    abs_val = abs(true_value)
    snr = abs_val / noise_scale if noise_scale > 0 else float("inf")
    return ColumnNoiseMetadata(
        noise_scale=noise_scale,
        sensitivity=sensitivity,
        mechanism="gaussian",
        ci_half_width_68=_Z_68 * noise_scale,
        ci_half_width_95=_Z_95 * noise_scale,
        ci_half_width_99=_Z_99 * noise_scale,
        signal_to_noise_ratio=snr,
        noise_dominates=(noise_scale >= abs_val),
    )


# ─── Exponential mechanism (Phase 3e: quantile / median) ────────────────────
#
# Rank-based utility following Smith (2011) "Privacy-Preserving Statistical
# Estimation with Optimal Convergence Rates". For a bounded numeric column
# with user-configured bounds [L, U] and sorted clipped sample
# x_1 ≤ … ≤ x_n ∈ [L, U], partition [L, U] into n+1 intervals:
#
#     I_0 = [L, x_1],  I_i = [x_i, x_{i+1}] for 1 ≤ i ≤ n−1,  I_n = [x_n, U]
#
# Utility of interval I_i for target quantile q ∈ (0, 1):
#     u(i) = −|i − q·n|
#
# Utility sensitivity Δu = 1 under the add/remove-one-record neighbor
# relation: adding or removing one record shifts the rank of any fixed
# y ∈ [L, U] by at most 1. We sample interval i with probability
# proportional to length(I_i) · exp(ε · u(i) / (2·Δu)) and then draw the
# return value uniformly from I_i. This yields (ε, 0)-DP — the
# accountant composes it as a pure-ε-DP mechanism (upper-bounded by
# Laplace(noise_multiplier=1/ε) in RDP — see shadow_accountant).


def exponential_quantile(
    sorted_clipped_values: Sequence[float],
    q: float,
    lower: float,
    upper: float,
    epsilon: float,
    rng: np.random.Generator,
) -> float:
    """Sample a DP estimate of the q-th quantile via the exponential mechanism.

    Args:
        sorted_clipped_values: Column values, pre-clipped to ``[lower, upper]``.
            May be unsorted; the function sorts defensively.
        q: Target quantile in the open interval (0, 1). 0.5 = median.
        lower, upper: Configured bounds for the column. Must satisfy
            ``lower < upper``.
        epsilon: Privacy budget for this mechanism invocation (> 0).
        rng: Seeded NumPy RNG for determinism.

    Returns:
        A float in ``[lower, upper]`` — a DP estimate of the q-th quantile.

    Raises:
        ValueError: on invalid q, epsilon, bounds, or empty input.
    """
    if not (0.0 < q < 1.0):
        raise ValueError(f"q must be in (0, 1), got {q}")
    if epsilon <= 0:
        raise ValueError(f"epsilon must be > 0, got {epsilon}")
    if not (lower < upper):
        raise ValueError(
            f"lower must be < upper, got lower={lower}, upper={upper}"
        )
    if len(sorted_clipped_values) == 0:
        raise ValueError("sorted_clipped_values must be non-empty")

    values = np.sort(np.clip(
        np.asarray(sorted_clipped_values, dtype=np.float64), lower, upper,
    ))
    n = len(values)
    target_rank = q * n

    # Boundaries = [lower, x_1, …, x_n, upper] → n+1 intervals, lengths ≥ 0.
    boundaries = np.empty(n + 2, dtype=np.float64)
    boundaries[0] = lower
    boundaries[1:n + 1] = values
    boundaries[n + 1] = upper
    lengths = np.diff(boundaries)

    indices = np.arange(n + 1, dtype=np.float64)
    utilities = -np.abs(indices - target_rank)

    # log(length_i) + ε·u(i)/2, with −∞ where length_i = 0 so the interval
    # contributes zero probability mass regardless of its utility.
    with np.errstate(divide="ignore"):
        log_lengths = np.where(lengths > 0.0, np.log(lengths), -np.inf)
    log_weights = log_lengths + (epsilon * utilities) / 2.0

    max_lw = float(np.max(log_weights))
    if not math.isfinite(max_lw):
        # Every interval has zero length — degenerate case where all
        # values equal both bounds. Return that single point.
        return float(values[0])

    weights = np.exp(log_weights - max_lw)
    probs = weights / weights.sum()

    idx = int(rng.choice(n + 1, p=probs))
    left, right = float(boundaries[idx]), float(boundaries[idx + 1])
    if right <= left:
        return left
    return float(rng.uniform(low=left, high=right))


def build_exponential_column_metadata(
    *,
    lower: float,
    upper: float,
    epsilon_query: float,
) -> ColumnNoiseMetadata:
    """ColumnNoiseMetadata for a quantile/median via exponential mechanism.

    The exponential mechanism does not add Laplace/Gaussian noise to a
    scalar answer — it samples a bounded output. Reporting additive
    ``ci_half_width_*`` values would be misleading, so:

      * ``ci_half_width_{68,95,99}`` are all set to ``(upper - lower) / 2``,
        the honest worst-case absolute error bound of any DP quantile
        estimate on this column. All three are equal on purpose: clients
        that compare 68/95/99 numerically will see "flat" widths, which
        signals "this is not a probabilistic additive CI".
      * ``uncertainty_type="range_bounded"`` makes the non-additive
        semantics machine-readable.
      * ``noise_scale`` reports ``(upper - lower) / ε`` — a coarse,
        order-of-magnitude indicator of how ε couples to the output
        range. NOT an additive σ; do not plug it into a Gaussian CI.
      * ``sensitivity = 1.0`` — utility sensitivity Δu, not data
        sensitivity. Reported for symmetry with other mechanisms.
      * ``signal_to_noise_ratio = 0.0`` and ``noise_dominates = False``
        — the additive SNR concept does not apply; we report 0 as a
        sentinel rather than invent a number.
    """
    span = max(0.0, float(upper) - float(lower))
    half_span = span / 2.0
    noise_scale = span / float(epsilon_query) if epsilon_query > 0 else span
    return ColumnNoiseMetadata(
        noise_scale=noise_scale,
        sensitivity=1.0,
        mechanism="exponential",
        ci_half_width_68=half_span,
        ci_half_width_95=half_span,
        ci_half_width_99=half_span,
        signal_to_noise_ratio=0.0,
        noise_dominates=False,
        uncertainty_type="range_bounded",
    )
