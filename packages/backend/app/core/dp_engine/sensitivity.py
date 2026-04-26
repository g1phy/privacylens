"""
Sensitivity computation for the Laplace mechanism (unbounded DP).

Unbounded DP sensitivity = worst-case change when adding or removing one record.

- COUNT(*):   1.0   (one record changes the count by exactly 1)
- SUM(col):   max - min  (a clamped value can differ by at most max-min)
- AVG(col):   (max - min) / group_size
              (with clamped values, adding one record changes the sum by
              at most max-min and the count by 1; combined sensitivity
              for the average = (max-min)/n, per group)
"""
from __future__ import annotations

from app.core.dataset_registry import ColumnConfig


def count_sensitivity() -> float:
    return 1.0


def sum_sensitivity(col: ColumnConfig) -> float:
    assert col.configured_min is not None and col.configured_max is not None
    return col.configured_max - col.configured_min


def avg_sensitivity(col: ColumnConfig, group_size: int) -> float:
    """Per-group sensitivity for AVG after clamping to [min, max]."""
    assert col.configured_min is not None and col.configured_max is not None
    n = max(1, group_size)
    return (col.configured_max - col.configured_min) / n
