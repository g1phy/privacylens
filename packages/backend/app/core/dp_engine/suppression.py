"""
Noisy threshold suppression for small groups.

Approach (unbounded DP):
  noisy_count = true_count + Laplace(0, 1 / epsilon_test)
  suppress if noisy_count < min_group_size

epsilon_test is fixed at 0.5 by default. In the main query pipeline it is
split off from the per-query allocation (see ``pipeline.EPSILON_TEST``), so
the combined cost is epsilon_test + epsilon_query = effective_epsilon.
Callers that charge suppression out of a separate budget (e.g. cohort
preview) may override ``epsilon_test``.

Using a noisy threshold instead of a sharp one prevents an attacker from
inferring whether a group is exactly at the threshold by submitting multiple
queries with slightly different filters.
"""
from __future__ import annotations

import numpy as np

DEFAULT_EPSILON_TEST: float = 0.5


def should_suppress(
    true_count: int,
    min_group_size: int,
    rng: np.random.Generator,
    epsilon_test: float = DEFAULT_EPSILON_TEST,
) -> bool:
    """Return True if this group should be suppressed.

    Adds Laplace noise with scale 1/epsilon_test before comparing to
    min_group_size so the threshold is randomised.
    """
    if epsilon_test <= 0:
        raise ValueError("epsilon_test must be positive")
    noise_scale = 1.0 / epsilon_test
    noise = float(rng.laplace(loc=0.0, scale=noise_scale))
    return (true_count + noise) < min_group_size
