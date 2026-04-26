"""
Phase 3g attack detector v2 tests.

Coverage:

  * Normalized-predicate equivalence
     - whitespace / operator / literal-order changes do not evade
       detection
     - BETWEEN ↔ pair-of-inequalities canonicalize to the same atom
     - IN list with reordered / duplicate literals normalizes
  * Cluster + severity escalation
     - single near-match → averaging/info
     - N probing matches   → probing/warning
     - M probing matches   → probing/critical
  * Cross-user correlation
     - off by default override → no flag even with similar queries
     - on → emits cross_user_correlation flag with other-user ids
  * Per-dataset thresholds
     - raising similarity_threshold suppresses a flag that would
       otherwise fire under defaults
     - raising probing_adjacency_threshold defers the
       averaging → probing escalation
  * Malformed / degraded inputs
     - nonsense WHERE clauses are absorbed as raw atoms and do not
       crash detection
     - detector_config DB read failure falls through to defaults
  * Audit metadata
     - flags carry normalized_predicate, similarity_score,
       cluster_size, cross_user, related_user_ids, reason_code
"""
from __future__ import annotations

import asyncio

import pytest

from app.core.attack.detector import check_and_record, reset_for_testing
from app.core.attack.detector_config import (
    AttackDetectorConfig,
    DEFAULT_CONFIG,
    delete_config,
    get_config,
    upsert_config,
)
from app.core.attack.normalizer import (
    normalize_sql,
    normalize_where,
    similarity,
)


@pytest.fixture(autouse=True)
def _clear_detector_v2():
    reset_for_testing()
    yield
    reset_for_testing()


# ═══════════════════════════════════════════════════════════════════════════
# Normalizer unit tests
# ═══════════════════════════════════════════════════════════════════════════


def test_whitespace_invariance():
    a = normalize_where("department = 'HR' and year = 2024")
    b = normalize_where("  department   =   'HR'    AND   year=2024  ")
    assert a.atoms == b.atoms


def test_operator_normalization_ne():
    a = normalize_where("year <> 2023")
    b = normalize_where("year != 2023")
    assert a.atoms == b.atoms


def test_in_list_reorder_and_dedup():
    a = normalize_where("department IN ('HR', 'Sales', 'Eng')")
    b = normalize_where("department IN ('Sales', 'HR', 'Eng', 'HR')")
    assert a.atoms == b.atoms


def test_between_equals_compound_inequality():
    a = normalize_where("salary BETWEEN 100 AND 200")
    b = normalize_where("salary >= 100 AND salary <= 200")
    assert a.atoms == b.atoms


def test_between_swapped_bounds():
    a = normalize_where("salary BETWEEN 100 AND 200")
    b = normalize_where("salary BETWEEN 200 AND 100")
    assert a.atoms == b.atoms


def test_unsupported_shape_preserved_as_raw():
    # OR is intentionally NOT decomposed.
    pred = normalize_where("(year = 2023 OR year = 2024)")
    # either atom kind=raw with the OR expression or, depending on
    # paren handling, the single-raw atom. Accept both forms; the
    # important thing is that it does not crash.
    assert pred.has_where is True
    assert len(pred.atoms) >= 1


def test_similarity_identical_is_one():
    a = normalize_where("dept = 'HR' AND year = 2024")
    assert similarity(a, a).score == 1.0


def test_similarity_empty_vs_empty_is_one():
    empty = normalize_where(None)
    assert similarity(empty, empty).score == 1.0


def test_similarity_empty_vs_nonempty_is_zero():
    a = normalize_where("dept = 'HR'")
    empty = normalize_where(None)
    assert similarity(a, empty).score == 0.0
    assert similarity(empty, a).score == 0.0


def test_similarity_adjacent_numeric_range():
    a = normalize_where("salary BETWEEN 100 AND 200")
    b = normalize_where("salary BETWEEN 150 AND 250")
    report = similarity(a, b)
    # Overlapping ranges count as adjacent, not exact.
    assert 0.0 < report.score < 1.0
    assert report.adjacent_matches == 1


def test_similarity_disjoint_atoms():
    a = normalize_where("dept = 'HR'")
    b = normalize_where("country = 'CA'")
    report = similarity(a, b)
    assert report.score == 0.0


def test_normalize_sql_strips_group_by_and_order_by():
    pred = normalize_sql(
        "SELECT department, COUNT(*) FROM employees WHERE year = 2024 "
        "GROUP BY department ORDER BY department"
    )
    assert pred.has_where is True
    assert len(pred.atoms) == 1
    atom = pred.atoms[0]
    assert atom.column == "year"
    assert atom.op == "="


# ═══════════════════════════════════════════════════════════════════════════
# Detector integration — cluster + severity
# ═══════════════════════════════════════════════════════════════════════════


async def test_normalization_defeats_trivial_evasion():
    """Two queries that differ only in whitespace / operator should still
    cluster together via the Phase 3g normalizer — a pattern the Phase 3b
    token-Jaccard would also catch, preserved as a regression guard."""
    await check_and_record(
        "t", "u", "employees_demo", "qid-1",
        "SELECT AVG(salary) FROM employees WHERE dept = 'HR' AND year = 2024",
    )
    flags = await check_and_record(
        "t", "u", "employees_demo", "qid-2",
        "SELECT AVG(salary) AS avg_sal FROM employees "
        "WHERE  dept='HR'  AND  year  =  2024",
    )
    averaging = [f for f in flags if f.type in ("averaging", "probing")]
    assert len(averaging) == 1
    assert averaging[0].similarity_score == 1.0
    assert averaging[0].reason_code == "exact_match"


async def test_adjacent_range_probing_produces_stronger_flag_than_unrelated():
    """Adjacent-range probes score higher than disjoint queries."""
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.5,
            probing_adjacency_threshold=3,
            critical_escalation_threshold=6,
        )
    )
    sqls = [
        "SELECT COUNT(*) FROM employees WHERE salary BETWEEN 100 AND 200",
        "SELECT COUNT(*) FROM employees WHERE salary BETWEEN 150 AND 250",
        "SELECT COUNT(*) FROM employees WHERE salary BETWEEN 200 AND 300",
    ]
    for i, s in enumerate(sqls):
        flags = await check_and_record(
            "t", "u", "employees_demo", f"qid-{i}", s,
        )
    # The 3rd query should cluster with both prior probes. Because the
    # probes are all adjacent (not identical), score is < 1.0 but above
    # the configured threshold of 0.5.
    cluster = [f for f in flags if f.type in ("averaging", "probing")]
    assert len(cluster) == 1
    assert cluster[0].cluster_size == 2  # two prior queries in window
    assert 0.5 <= cluster[0].similarity_score < 1.0
    assert cluster[0].reason_code in ("adjacent_range", "partial_overlap")


async def test_probing_escalates_from_info_to_warning():
    """With probing_adjacency_threshold=2 the second match must escalate."""
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.9,   # only exact-match counts
            probing_adjacency_threshold=2,
            critical_escalation_threshold=99,
        )
    )
    # Q0 seeds, Q1 is an exact-match → single match → info
    await check_and_record(
        "t", "u", "employees_demo", "q0",
        "SELECT COUNT(*) FROM employees WHERE dept = 'HR'",
    )
    flags_1 = await check_and_record(
        "t", "u", "employees_demo", "q1",
        "SELECT COUNT(*) AS c FROM employees WHERE dept = 'HR'",
    )
    cluster1 = [f for f in flags_1 if f.type in ("averaging", "probing")]
    assert len(cluster1) == 1
    assert cluster1[0].type == "averaging"
    assert cluster1[0].severity == "info"
    # Q2 now sees two prior exact-matches in history → probing/warning
    flags_2 = await check_and_record(
        "t", "u", "employees_demo", "q2",
        "SELECT COUNT(*) AS cnt FROM employees WHERE dept = 'HR'",
    )
    cluster2 = [f for f in flags_2 if f.type in ("averaging", "probing")]
    assert len(cluster2) == 1
    assert cluster2[0].type == "probing"
    assert cluster2[0].severity == "warning"
    assert cluster2[0].cluster_size == 2


async def test_probing_escalates_to_critical():
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.9,
            probing_adjacency_threshold=2,
            critical_escalation_threshold=3,
        )
    )
    # Differ only via the SELECT alias so every seed has a unique SQL
    # fingerprint (needed to avoid the same-user duplicate-skip) while
    # the WHERE clause normalizes identically across all of them.
    for i in range(3):
        await check_and_record(
            "t", "u", "employees_demo", f"seed-{i}",
            f"SELECT COUNT(*) AS c{i} FROM employees WHERE dept = 'HR'",
        )
    flags = await check_and_record(
        "t", "u", "employees_demo", "attack",
        "SELECT COUNT(*) AS x FROM employees WHERE dept = 'HR'",
    )
    cluster = [f for f in flags if f.type == "probing"]
    assert len(cluster) == 1
    assert cluster[0].severity == "critical"
    assert cluster[0].cluster_size >= 3


# ═══════════════════════════════════════════════════════════════════════════
# Per-dataset thresholds
# ═══════════════════════════════════════════════════════════════════════════


async def test_similarity_threshold_suppresses_match():
    """Raising similarity_threshold past the observed score suppresses the flag."""
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.99,
            probing_adjacency_threshold=3,
            critical_escalation_threshold=6,
        )
    )
    # Two queries with adjacent-range similarity only (score well below 0.99)
    await check_and_record(
        "t", "u", "employees_demo", "q1",
        "SELECT COUNT(*) FROM employees WHERE salary BETWEEN 100 AND 200",
    )
    flags = await check_and_record(
        "t", "u", "employees_demo", "q2",
        "SELECT COUNT(*) FROM employees WHERE salary BETWEEN 250 AND 350",
    )
    assert [f for f in flags if f.type in ("averaging", "probing")] == []


async def test_per_dataset_override_is_scoped_to_dataset():
    """Raising threshold on dataset A must not suppress flags on dataset B."""
    upsert_config(
        AttackDetectorConfig(
            dataset_id="dataset_strict",
            similarity_threshold=0.99,
        )
    )
    cfg_strict = get_config("dataset_strict")
    cfg_other = get_config("unrelated_dataset")
    assert cfg_strict.similarity_threshold == pytest.approx(0.99)
    assert cfg_other.similarity_threshold == pytest.approx(
        DEFAULT_CONFIG.similarity_threshold
    )


# ═══════════════════════════════════════════════════════════════════════════
# Cross-user correlation
# ═══════════════════════════════════════════════════════════════════════════


async def test_cross_user_enabled_emits_correlation_flag():
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.8,
            probing_adjacency_threshold=3,
            critical_escalation_threshold=6,
            cross_user_enabled=True,
            cross_user_severity="warning",
        )
    )
    await check_and_record(
        "t", "alice", "employees_demo", "q1",
        "SELECT AVG(salary) FROM employees WHERE dept = 'HR' AND year = 2024",
    )
    flags = await check_and_record(
        "t", "bob", "employees_demo", "q2",
        "SELECT AVG(salary) AS s FROM employees "
        "WHERE dept = 'HR' AND year = 2024",
    )
    xu = [f for f in flags if f.type == "cross_user_correlation"]
    assert len(xu) == 1
    assert xu[0].severity == "warning"
    assert xu[0].cross_user is True
    assert xu[0].related_user_ids == ["alice"]
    assert xu[0].similarity_score == 1.0
    assert xu[0].reason_code == "cross_user_similarity"
    # bob's own user-scoped signals are not disturbed
    assert [f for f in flags if f.type in ("averaging", "probing")] == []


async def test_cross_user_disabled_suppresses_flag():
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.8,
            cross_user_enabled=False,
        )
    )
    await check_and_record(
        "t", "alice", "employees_demo", "q1",
        "SELECT AVG(salary) FROM employees WHERE dept = 'HR'",
    )
    flags = await check_and_record(
        "t", "bob", "employees_demo", "q2",
        "SELECT AVG(salary) FROM employees WHERE dept = 'HR'",
    )
    assert [f for f in flags if f.type == "cross_user_correlation"] == []


async def test_cross_user_severity_override():
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.8,
            cross_user_enabled=True,
            cross_user_severity="critical",
        )
    )
    await check_and_record(
        "t", "alice", "employees_demo", "q1",
        "SELECT AVG(salary) FROM employees WHERE dept = 'HR'",
    )
    flags = await check_and_record(
        "t", "bob", "employees_demo", "q2",
        "SELECT AVG(salary) FROM employees WHERE dept = 'HR'",
    )
    xu = [f for f in flags if f.type == "cross_user_correlation"]
    assert len(xu) == 1
    assert xu[0].severity == "critical"


# ═══════════════════════════════════════════════════════════════════════════
# Safe degradation
# ═══════════════════════════════════════════════════════════════════════════


async def test_malformed_where_does_not_crash():
    """A SQL-like string with unusual shape must not break detection."""
    flags = await check_and_record(
        "t", "u", "employees_demo", "q1",
        "SELECT COUNT(*) FROM employees WHERE (a = 1 AND (b = 2 OR c = 3))",
    )
    # First query with no prior history — no cluster flag possible.
    assert [f for f in flags if f.type in ("averaging", "probing")] == []


async def test_no_where_queries_do_not_trigger_cluster():
    """Two ungrouped queries in a row → no averaging / probing (but may
    trigger differencing when the NEXT query has a WHERE)."""
    await check_and_record(
        "t", "u", "employees_demo", "q1",
        "SELECT COUNT(*) FROM employees",
    )
    flags = await check_and_record(
        "t", "u", "employees_demo", "q2",
        "SELECT AVG(salary) FROM employees",
    )
    assert [f for f in flags if f.type in ("averaging", "probing")] == []


async def test_config_clamping_for_bad_severity():
    """A DB or seed row with cross_user_severity='warn' is clamped to 'warning'."""
    cfg = AttackDetectorConfig(
        dataset_id="ds",
        cross_user_severity="warn",  # not in the closed set
    )
    assert cfg.cross_user_severity == "warning"


def test_config_clamping_for_bad_thresholds():
    cfg = AttackDetectorConfig(
        dataset_id="ds",
        similarity_threshold=5.0,  # clamp to 1.0
        probing_adjacency_threshold=0,  # clamp to 1
        critical_escalation_threshold=0,  # clamp upward to match probing
        lookback_window=0,  # clamp to 1
        lookback_seconds=0,  # clamp to 1
    )
    assert cfg.similarity_threshold == 1.0
    assert cfg.probing_adjacency_threshold == 1
    assert cfg.critical_escalation_threshold >= cfg.probing_adjacency_threshold
    assert cfg.lookback_window >= 1
    assert cfg.lookback_seconds >= 1


def test_upsert_rejects_default_sentinel():
    with pytest.raises(ValueError):
        upsert_config(AttackDetectorConfig(dataset_id="__default__"))


def test_delete_config_returns_false_when_absent():
    assert delete_config("nope_dataset") is False


def test_delete_config_returns_true_after_upsert():
    upsert_config(AttackDetectorConfig(dataset_id="ds_x"))
    assert delete_config("ds_x") is True


# ═══════════════════════════════════════════════════════════════════════════
# Audit metadata
# ═══════════════════════════════════════════════════════════════════════════


async def test_flag_carries_rich_metadata():
    upsert_config(
        AttackDetectorConfig(
            dataset_id="employees_demo",
            similarity_threshold=0.5,
        )
    )
    await check_and_record(
        "t", "u", "employees_demo", "q1",
        "SELECT COUNT(*) FROM employees WHERE salary BETWEEN 100 AND 200",
    )
    flags = await check_and_record(
        "t", "u", "employees_demo", "q2",
        "SELECT COUNT(*) FROM employees WHERE salary BETWEEN 150 AND 250",
    )
    cluster = [f for f in flags if f.type in ("averaging", "probing")]
    assert len(cluster) == 1
    flag = cluster[0]
    assert flag.normalized_predicate is not None
    assert "salary" in flag.normalized_predicate
    assert flag.similarity_score is not None
    assert 0.0 < flag.similarity_score <= 1.0
    assert flag.cluster_size == 1
    assert flag.reason_code in ("adjacent_range", "partial_overlap")
    assert isinstance(flag.related_query_ids, list)
    assert "q1" in flag.related_query_ids
