"""
Regression tests for app/core/attack/detector.py — Phase 3b behaviors.

These are the pre-3g invariants that must continue to hold after the
Phase 3g upgrade: first-query has no flag, differencing fires when a
subgroup query follows an ungrouped one, exact-duplicate SQL doesn't
trigger averaging, different users are isolated, and reset clears
state. The detailed Phase 3g tests (normalization, clustering,
cross-user, thresholds, severities) live in test_attack_detector_v2.py.

``check_and_record`` is async — ``asyncio_mode=auto`` picks up plain
``async def`` functions.
"""
import pytest

from app.core.attack.detector import check_and_record, reset_for_testing


@pytest.fixture(autouse=True)
def clear_detector():
    reset_for_testing()
    yield
    reset_for_testing()


async def test_no_flag_on_first_query():
    flags = await check_and_record(
        "t", "u", "employees_demo", "qid-1",
        "SELECT COUNT(*) FROM employees"
    )
    assert flags == []


async def test_differencing_flag_ungrouped_then_grouped():
    await check_and_record(
        "t", "u", "employees_demo", "qid-1",
        "SELECT AVG(salary) FROM employees",
    )
    flags = await check_and_record(
        "t", "u", "employees_demo", "qid-2",
        "SELECT AVG(salary) FROM employees WHERE department = 'HR'",
    )
    diff = [f for f in flags if f.type == "differencing"]
    assert len(diff) == 1
    assert diff[0].severity == "warning"
    assert "qid-1" in diff[0].related_query_ids


async def test_no_differencing_flag_if_all_have_where():
    await check_and_record(
        "t", "u", "employees_demo", "qid-1",
        "SELECT COUNT(*) FROM employees WHERE year = 2022",
    )
    flags = await check_and_record(
        "t", "u", "employees_demo", "qid-2",
        "SELECT COUNT(*) FROM employees WHERE year = 2023",
    )
    assert [f for f in flags if f.type == "differencing"] == []


async def test_exact_duplicate_no_averaging():
    """Exact same SQL is treated as a cache-ish no-op, not a fresh signal."""
    sql = "SELECT AVG(salary) FROM employees WHERE department = 'HR'"
    await check_and_record("t", "u", "employees_demo", "qid-1", sql)
    flags = await check_and_record("t", "u", "employees_demo", "qid-2", sql)
    assert [f for f in flags if f.type in ("averaging", "probing")] == []


async def test_different_users_isolated_per_user_signal():
    """Per-user differencing / averaging is scoped to the user.

    Cross-user queries now surface via ``cross_user_correlation`` only
    (tested in test_attack_detector_v2.py); the historical
    "no per-user flag fires when the prior query was someone else's"
    invariant must still hold.
    """
    await check_and_record(
        "t", "user_a", "employees_demo", "qid-1",
        "SELECT COUNT(*) FROM employees",
    )
    flags = await check_and_record(
        "t", "user_b", "employees_demo", "qid-2",
        "SELECT COUNT(*) FROM employees WHERE year = 2023",
    )
    # user_b's own history is empty → no differencing / averaging / probing.
    assert [f for f in flags if f.type in ("differencing", "averaging", "probing")] == []


async def test_reset_clears_state():
    await check_and_record(
        "t", "u", "employees_demo", "qid-1",
        "SELECT AVG(salary) FROM employees",
    )
    reset_for_testing()
    flags = await check_and_record(
        "t", "u", "employees_demo", "qid-2",
        "SELECT AVG(salary) FROM employees WHERE department = 'HR'",
    )
    assert [f for f in flags if f.type == "differencing"] == []
