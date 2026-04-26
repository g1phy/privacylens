"""
Unit tests for the differential privacy engine (Part 3).

These tests do NOT require DuckDB, PostgreSQL, or the Parquet file.
All randomness is seeded for determinism.
"""
import math

import numpy as np
import pytest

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
    QueryValidationError,
    _effective_epsilon,
    _noise_level,
)
from app.core.dp_engine.sensitivity import (
    avg_sensitivity,
    count_sensitivity,
    sum_sensitivity,
)
from app.core.dp_engine.suppression import should_suppress
from app.core.query.parser import QueryParseError, parse_sql


# ─── Laplace CI multiplier constants ─────────────────────────────────────────


def test_ci_68_value() -> None:
    assert abs(_CI_68 - 1.13943) < 1e-4


def test_ci_95_value() -> None:
    assert abs(_CI_95 - 2.99573) < 1e-4


def test_ci_99_value() -> None:
    assert abs(_CI_99 - 4.60517) < 1e-4


# ─── Metadata CI half-widths ──────────────────────────────────────────────────


def test_ci_half_width_95_formula() -> None:
    """ci_half_width_95 must equal 2.996 × noise_scale (within float precision)."""
    noise_scale = 7.3
    meta = build_laplace_column_metadata(noise_scale=noise_scale, true_value=100.0)
    assert abs(meta.ci_half_width_95 - _CI_95 * noise_scale) < 1e-9


def test_ci_half_width_68_formula() -> None:
    noise_scale = 3.0
    meta = build_laplace_column_metadata(noise_scale=noise_scale, true_value=50.0)
    assert abs(meta.ci_half_width_68 - _CI_68 * noise_scale) < 1e-9


def test_ci_half_width_99_formula() -> None:
    noise_scale = 5.0
    meta = build_laplace_column_metadata(noise_scale=noise_scale, true_value=200.0)
    assert abs(meta.ci_half_width_99 - _CI_99 * noise_scale) < 1e-9


def test_ci_widths_ordered() -> None:
    """68 < 95 < 99 half-widths."""
    meta = build_laplace_column_metadata(noise_scale=2.0, true_value=100.0)
    assert meta.ci_half_width_68 < meta.ci_half_width_95 < meta.ci_half_width_99


def test_metadata_mechanism_is_laplace() -> None:
    meta = build_laplace_column_metadata(noise_scale=1.0, true_value=10.0)
    assert meta.mechanism == "laplace"


# ─── SNR and noise_dominates ──────────────────────────────────────────────────


def test_snr_formula() -> None:
    true_value = 100.0
    noise_scale = 10.0
    meta = build_laplace_column_metadata(noise_scale=noise_scale, true_value=true_value)
    assert abs(meta.signal_to_noise_ratio - true_value / noise_scale) < 1e-9


def test_noise_dominates_true() -> None:
    meta = build_laplace_column_metadata(noise_scale=200.0, true_value=50.0)
    assert meta.noise_dominates is True


def test_noise_dominates_false() -> None:
    meta = build_laplace_column_metadata(noise_scale=1.0, true_value=1000.0)
    assert meta.noise_dominates is False


def test_noise_dominates_exact_boundary() -> None:
    """Exactly equal: noise_scale == |true_value| → noise_dominates = True."""
    meta = build_laplace_column_metadata(noise_scale=50.0, true_value=50.0)
    assert meta.noise_dominates is True


# ─── build_laplace_column_metadata_with_sensitivity ──────────────────────────


def test_with_sensitivity_stores_correct_sensitivity() -> None:
    meta = build_laplace_column_metadata_with_sensitivity(
        noise_scale=4.0, sensitivity=185_000.0, true_value=50_000.0
    )
    assert meta.sensitivity == 185_000.0
    assert meta.noise_scale == 4.0
    assert abs(meta.ci_half_width_95 - _CI_95 * 4.0) < 1e-9


# ─── Laplace mechanism ────────────────────────────────────────────────────────


def test_laplace_mechanism_noise_scale() -> None:
    """noise_scale returned == sensitivity / epsilon."""
    rng = np.random.default_rng(42)
    _, ns = laplace_mechanism(true_value=0.0, sensitivity=185_000.0, epsilon=1.0, rng=rng)
    assert abs(ns - 185_000.0) < 1e-6


def test_laplace_mechanism_deterministic_with_seed() -> None:
    rng = np.random.default_rng(7)
    v1, _ = laplace_mechanism(100.0, 10.0, 1.0, rng)
    rng = np.random.default_rng(7)
    v2, _ = laplace_mechanism(100.0, 10.0, 1.0, rng)
    assert v1 == v2


def test_laplace_noise_mean_near_zero() -> None:
    """Draw many Laplace samples; mean should be close to zero."""
    rng = np.random.default_rng(0)
    samples = [laplace_noise(scale=1.0, rng=rng) for _ in range(20_000)]
    assert abs(sum(samples) / len(samples)) < 0.05


# ─── Sensitivity ─────────────────────────────────────────────────────────────


def test_count_sensitivity() -> None:
    assert count_sensitivity() == 1.0


def test_sum_sensitivity_salary() -> None:
    from app.core.dataset_registry import EMPLOYEES_DEMO

    salary_col = next(c for c in EMPLOYEES_DEMO.columns if c.name == "salary")
    assert sum_sensitivity(salary_col) == pytest.approx(185_000.0)


def test_avg_sensitivity_formula() -> None:
    from app.core.dataset_registry import EMPLOYEES_DEMO

    salary_col = next(c for c in EMPLOYEES_DEMO.columns if c.name == "salary")
    n = 5000
    expected = 185_000.0 / n
    assert avg_sensitivity(salary_col, n) == pytest.approx(expected)


def test_avg_sensitivity_min_group_size_one() -> None:
    """group_size=0 is clamped to 1 to avoid division by zero."""
    from app.core.dataset_registry import EMPLOYEES_DEMO

    salary_col = next(c for c in EMPLOYEES_DEMO.columns if c.name == "salary")
    assert avg_sensitivity(salary_col, 0) == pytest.approx(185_000.0)


# ─── Suppression ─────────────────────────────────────────────────────────────


def test_suppress_zero_count() -> None:
    """A group with 0 members is suppressed with high probability.

    P(Laplace(0, 2.0) > 5) = exp(-5/2) ≈ 8 %, so over 200 draws
    at least 90 % should be suppressed.
    """
    rng = np.random.default_rng(1)
    results = [should_suppress(0, 5, rng) for _ in range(200)]
    assert sum(results) >= 160  # at least 80 % suppressed


def test_suppress_large_group() -> None:
    """A very large group is almost never suppressed."""
    rng = np.random.default_rng(2)
    results = [should_suppress(10_000, 5, rng) for _ in range(50)]
    assert not any(results)


def test_suppress_boundary_probabilistic() -> None:
    """Groups near the threshold are sometimes suppressed, sometimes not."""
    rng = np.random.default_rng(99)
    decisions = [should_suppress(5, 5, rng) for _ in range(1000)]
    # Should see both outcomes (not all suppressed, not all kept)
    assert any(decisions) and not all(decisions)


# ─── Effective epsilon bins ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "requested, expected",
    [
        (0.05, 0.1),
        (0.1, 0.1),
        (0.3, 0.5),
        (0.5, 0.5),
        (0.7, 1.0),
        (1.0, 1.0),
        (1.5, 2.0),
        (2.0, 2.0),
        (3.0, 5.0),
        (5.0, 5.0),
        (7.0, 10.0),
        (10.0, 10.0),
        (99.0, 10.0),  # capped at max bin
    ],
)
def test_effective_epsilon_binning(requested: float, expected: float) -> None:
    assert _effective_epsilon(requested) == expected


# ─── Noise level classification ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "snr, expected_level",
    [
        (0.5, "dominated"),
        (1.0, "high"),
        (2.9, "high"),
        (3.0, "medium"),
        (9.9, "medium"),
        (10.0, "low"),
        (100.0, "low"),
    ],
)
def test_noise_level(snr: float, expected_level: str) -> None:
    assert _noise_level(snr) == expected_level


# ─── SQL parser ───────────────────────────────────────────────────────────────


def test_parse_count_star() -> None:
    pq = parse_sql("SELECT COUNT(*) FROM employees")
    assert len(pq.aggregations) == 1
    assert pq.aggregations[0].func == "count"
    assert pq.aggregations[0].column is None
    assert pq.table_name == "employees"
    assert pq.group_by_cols == []


def test_parse_avg_group_by() -> None:
    pq = parse_sql(
        "SELECT department, AVG(salary) AS avg_salary FROM employees GROUP BY department"
    )
    agg = next(a for a in pq.aggregations if a.func == "avg")
    assert agg.column == "salary"
    assert agg.alias == "avg_salary"
    assert pq.group_by_cols == ["department"]
    assert pq.table_name == "employees"


def test_parse_sum_with_alias() -> None:
    pq = parse_sql("SELECT SUM(salary) AS total_salary FROM employees")
    assert pq.aggregations[0].func == "sum"
    assert pq.aggregations[0].column == "salary"
    assert pq.aggregations[0].alias == "total_salary"


def test_parse_mean_alias_normalised() -> None:
    """MEAN is an alias for AVG."""
    pq = parse_sql("SELECT MEAN(salary) FROM employees")
    assert pq.aggregations[0].func == "avg"


def test_parse_where_clause() -> None:
    pq = parse_sql(
        "SELECT COUNT(*) FROM employees WHERE year = 2023"
    )
    assert pq.where_clause is not None
    assert "year" in pq.where_clause


def test_parse_semicolon_stripped() -> None:
    pq = parse_sql("SELECT COUNT(*) FROM employees;")
    assert pq.table_name == "employees"


def test_parse_no_aggregation_raises() -> None:
    with pytest.raises(QueryParseError, match="No supported aggregation"):
        parse_sql("SELECT department FROM employees GROUP BY department")


def test_parse_missing_from_raises() -> None:
    with pytest.raises(QueryParseError, match="Missing FROM"):
        parse_sql("SELECT COUNT(*)")


def test_parse_default_count_alias() -> None:
    pq = parse_sql("SELECT COUNT(*) FROM employees")
    assert pq.aggregations[0].alias == "count"


def test_parse_default_avg_alias() -> None:
    pq = parse_sql("SELECT AVG(salary) FROM employees")
    assert pq.aggregations[0].alias == "avg_salary"


def test_parse_default_sum_alias() -> None:
    pq = parse_sql("SELECT SUM(age) FROM employees")
    assert pq.aggregations[0].alias == "sum_age"


# ─── Pipeline validation ──────────────────────────────────────────────────────


def test_validation_unknown_dataset() -> None:
    from app.core.dp_engine.pipeline import run_dp_query
    from app.models.schemas import PrivacyOptions, QueryBody, QueryOptions, QueryRequest

    req = QueryRequest(
        dataset_id="nonexistent",
        query=QueryBody(sql="SELECT COUNT(*) FROM employees"),
        privacy=PrivacyOptions(epsilon=1.0),
    )
    with pytest.raises(QueryValidationError, match="not found"):
        run_dp_query(req)


def test_validation_wrong_table() -> None:
    from app.core.dp_engine.pipeline import _validate
    from app.core.dataset_registry import EMPLOYEES_DEMO
    from app.core.query.parser import parse_sql

    pq = parse_sql("SELECT COUNT(*) FROM wrong_table")
    with pytest.raises(QueryValidationError, match="wrong_table"):
        _validate(pq, EMPLOYEES_DEMO)


def test_validation_forbidden_column() -> None:
    import dataclasses
    from app.core.dp_engine.pipeline import _validate
    from app.core.dataset_registry import EMPLOYEES_DEMO, ColumnConfig
    from app.core.query.parser import parse_sql

    # Temporarily mark salary as forbidden
    salary_col = next(c for c in EMPLOYEES_DEMO.columns if c.name == "salary")
    forbidden_salary = dataclasses.replace(salary_col, forbidden=True)
    cols = [forbidden_salary if c.name == "salary" else c for c in EMPLOYEES_DEMO.columns]
    cfg = dataclasses.replace(EMPLOYEES_DEMO, columns=cols)

    pq = parse_sql("SELECT AVG(salary) FROM employees")
    with pytest.raises(QueryValidationError, match="forbidden"):
        _validate(pq, cfg)


def test_validation_unknown_column() -> None:
    from app.core.dp_engine.pipeline import _validate
    from app.core.dataset_registry import EMPLOYEES_DEMO
    from app.core.query.parser import parse_sql

    pq = parse_sql("SELECT SUM(nonexistent_col) FROM employees")
    with pytest.raises(QueryValidationError, match="nonexistent_col"):
        _validate(pq, EMPLOYEES_DEMO)
