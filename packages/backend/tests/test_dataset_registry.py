"""
Tests for the DB-backed dataset registry (Phase 2.9) and bounds validation
(Phase 2.10).

The suite runs with ``STORAGE_BACKEND=memory`` (see conftest.py), so the
repository uses its in-process seed instead of talking to PostgreSQL. That
still exercises every read path the app relies on — ``DATASETS.get`` /
``.values`` / ``.items`` — and keeps the tests hermetic.

Bounds validation is the critical DP invariant, so it's covered against
the real demo Parquet file: a dataset whose configured bounds match the
data must validate, and a dataset whose bounds contradict the data must
fail unless ``force=True`` is passed.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import dataset_repository
from app.core.dataset_bounds import (
    BoundsViolationError,
    validate_bounds,
)
from app.core.dataset_registry import (
    DATASETS,
    ColumnConfig,
    DatasetConfig,
    EMPLOYEES_DEMO,
)


# ─── Registry / repository basics ────────────────────────────────────────────


def test_datasets_proxy_exposes_demo_dataset() -> None:
    assert "employees_demo" in DATASETS
    assert DATASETS.get("employees_demo") is not None
    assert DATASETS["employees_demo"].display_name == "Employees Demo"
    assert DATASETS.get("nope") is None


def test_datasets_proxy_iteration_and_items() -> None:
    keys = list(DATASETS)
    assert "employees_demo" in keys
    items = dict(DATASETS.items())
    assert items["employees_demo"].table_name == "employees"
    assert len(DATASETS) >= 1


def test_repository_upsert_adds_and_retrieves_dataset() -> None:
    new = DatasetConfig(
        dataset_id="tiny_demo",
        display_name="Tiny Demo",
        description="",
        parquet_path="data/tiny_demo.parquet",
        table_name="tiny_demo",
        row_count_approx=10,
        epsilon_budget_total=1.0,
        min_group_size=2,
        allowed_aggregations=["count"],
        columns=[
            ColumnConfig(
                name="x",
                type="integer",
                configured_min=0.0,
                configured_max=100.0,
                default_sensitivity=100.0,
            ),
        ],
    )
    dataset_repository.upsert(new)
    got = dataset_repository.get("tiny_demo")
    assert got is not None
    assert got.columns[0].name == "x"
    # Through the public proxy too
    assert "tiny_demo" in DATASETS


def test_repository_delete_removes_dataset() -> None:
    dataset_repository.upsert(
        DatasetConfig(
            dataset_id="todelete",
            display_name="To Delete",
            description="",
            parquet_path="data/none.parquet",
            table_name="todelete",
            row_count_approx=0,
            epsilon_budget_total=1.0,
            min_group_size=5,
            allowed_aggregations=["count"],
            columns=[
                ColumnConfig(
                    name="x",
                    type="integer",
                    configured_min=0.0,
                    configured_max=1.0,
                )
            ],
        )
    )
    assert dataset_repository.delete("todelete") is True
    assert dataset_repository.get("todelete") is None
    # Second delete is a no-op
    assert dataset_repository.delete("todelete") is False


# ─── API contracts still hold ────────────────────────────────────────────────


def test_get_datasets_endpoint_lists_demo(client: TestClient) -> None:
    r = client.get("/v1/datasets")
    assert r.status_code == 200
    payload = r.json()
    ids = [d["dataset_id"] for d in payload["datasets"]]
    assert "employees_demo" in ids
    demo = next(d for d in payload["datasets"] if d["dataset_id"] == "employees_demo")
    # Contract fields the frontend relies on.
    for key in (
        "display_name",
        "description",
        "row_count_approx",
        "allowed_aggregations",
        "epsilon_budget_total",
        "min_group_size",
    ):
        assert key in demo


def test_get_dataset_schema_endpoint(client: TestClient) -> None:
    r = client.get("/v1/datasets/employees_demo/schema")
    assert r.status_code == 200
    payload = r.json()
    assert payload["dataset_id"] == "employees_demo"
    assert payload["table_name"] == "employees"
    col_names = [c["name"] for c in payload["columns"]]
    assert "salary" in col_names
    # Column-level bounds and metadata must round-trip unchanged.
    salary = next(c for c in payload["columns"] if c["name"] == "salary")
    assert salary["configured_min"] == 35_000.0
    assert salary["configured_max"] == 220_000.0
    assert salary["forbidden"] is False


def test_unknown_dataset_returns_404(client: TestClient) -> None:
    r = client.get("/v1/datasets/does_not_exist/schema")
    assert r.status_code == 404


# ─── Bounds validation ──────────────────────────────────────────────────────


_DEMO_PARQUET = (
    Path(__file__).resolve().parents[3] / "data" / "employees_demo.parquet"
)


def _demo_parquet_available() -> bool:
    return _DEMO_PARQUET.exists()


@pytest.mark.skipif(
    not _demo_parquet_available(),
    reason="employees_demo.parquet not present — run data/generate_demo.py",
)
def test_validate_bounds_passes_for_demo_dataset() -> None:
    report = validate_bounds(EMPLOYEES_DEMO, parquet_path=_DEMO_PARQUET)
    assert report.ok, report.summary()
    assert report.total_rows > 0
    # Every numeric/integer column with bounds should appear in the report.
    checked = {c.name for c in report.columns}
    assert "salary" in checked
    assert "age" in checked


@pytest.mark.skipif(
    not _demo_parquet_available(),
    reason="employees_demo.parquet not present — run data/generate_demo.py",
)
def test_validate_bounds_fails_when_configured_max_too_low() -> None:
    # Shrink the salary ceiling below the observed max — validation must reject.
    tightened_cols = [
        dataclasses.replace(c, configured_max=1.0)
        if c.name == "salary"
        else c
        for c in EMPLOYEES_DEMO.columns
    ]
    cfg = dataclasses.replace(EMPLOYEES_DEMO, columns=tightened_cols)

    with pytest.raises(BoundsViolationError) as ei:
        validate_bounds(cfg, parquet_path=_DEMO_PARQUET)
    msg = str(ei.value)
    assert "salary" in msg
    assert "observed_max" in msg


@pytest.mark.skipif(
    not _demo_parquet_available(),
    reason="employees_demo.parquet not present — run data/generate_demo.py",
)
def test_validate_bounds_force_returns_report_without_raising() -> None:
    tightened_cols = [
        dataclasses.replace(c, configured_min=999999.0, configured_max=1_000_000.0)
        if c.name == "salary"
        else c
        for c in EMPLOYEES_DEMO.columns
    ]
    cfg = dataclasses.replace(EMPLOYEES_DEMO, columns=tightened_cols)

    report = validate_bounds(cfg, parquet_path=_DEMO_PARQUET, force=True)
    assert not report.ok
    assert any(v.startswith("column 'salary'") for v in report.violations)


def test_validate_bounds_raises_when_parquet_missing(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.parquet"
    cfg = dataclasses.replace(EMPLOYEES_DEMO, parquet_path=str(missing))
    with pytest.raises(FileNotFoundError):
        validate_bounds(cfg, parquet_path=missing)


# ─── Registration script ────────────────────────────────────────────────────


def test_register_dataset_script_parse_config_rejects_missing_fields() -> None:
    from scripts.register_dataset import parse_config

    with pytest.raises(ValueError):
        parse_config({"dataset_id": "x"})


def test_register_dataset_script_rejects_numeric_without_bounds() -> None:
    from scripts.register_dataset import parse_config

    with pytest.raises(ValueError):
        parse_config(
            {
                "dataset_id": "d",
                "display_name": "D",
                "parquet_path": "data/x.parquet",
                "table_name": "d",
                "allowed_aggregations": ["count"],
                "columns": [
                    {"name": "amount", "type": "numeric"}  # missing bounds
                ],
            }
        )


def test_register_dataset_script_rejects_inverted_bounds() -> None:
    from scripts.register_dataset import parse_config

    with pytest.raises(ValueError):
        parse_config(
            {
                "dataset_id": "d",
                "display_name": "D",
                "parquet_path": "data/x.parquet",
                "table_name": "d",
                "allowed_aggregations": ["count"],
                "columns": [
                    {
                        "name": "amount",
                        "type": "numeric",
                        "configured_min": 100,
                        "configured_max": 50,
                    }
                ],
            }
        )


def test_register_dataset_script_rejects_duplicate_column_names() -> None:
    from scripts.register_dataset import parse_config

    with pytest.raises(ValueError):
        parse_config(
            {
                "dataset_id": "d",
                "display_name": "D",
                "parquet_path": "data/x.parquet",
                "table_name": "d",
                "allowed_aggregations": ["count"],
                "columns": [
                    {"name": "x", "type": "integer", "configured_min": 0, "configured_max": 1},
                    {"name": "x", "type": "integer", "configured_min": 0, "configured_max": 1},
                ],
            }
        )
