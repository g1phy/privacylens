"""
Phase A dataset onboarding tests.

Covers the new audit-emitting `register` / `archive` helpers in
`app.core.dataset_repository`, the column-set diff machinery, and the
archived-dataset filtering at the API edge.

The tests run against the in-memory backend (see conftest.py) so they
never touch PostgreSQL — but the soft-delete + diff logic is identical
on both backends, so coverage transfers.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import audit_store
from app.core import dataset_repository
from app.core.dataset_registry import (
    ColumnConfig,
    DatasetConfig,
)


def _make_cfg(
    *,
    dataset_id: str = "tiny_demo",
    extra_col: bool = False,
    salary_max: float = 200_000.0,
) -> DatasetConfig:
    cols = [
        ColumnConfig(
            name="employee_id",
            type="integer",
            configured_min=1.0,
            configured_max=1000.0,
            default_sensitivity=999.0,
        ),
        ColumnConfig(
            name="salary",
            type="numeric",
            configured_min=20_000.0,
            configured_max=salary_max,
            default_sensitivity=salary_max - 20_000.0,
        ),
    ]
    if extra_col:
        cols.append(
            ColumnConfig(
                name="department",
                type="categorical",
                categories=["Eng", "HR"],
            )
        )
    return DatasetConfig(
        dataset_id=dataset_id,
        display_name="Tiny Demo",
        description="",
        parquet_path="data/tiny_demo.parquet",
        table_name="tiny_demo_view",
        row_count_approx=10,
        epsilon_budget_total=1.0,
        min_group_size=1,
        allowed_aggregations=["count", "sum"],
        columns=cols,
    )


# ─── Diff helpers ────────────────────────────────────────────────────────────


def test_compute_column_diff_returns_none_when_identical() -> None:
    a = _make_cfg()
    b = _make_cfg()
    assert dataset_repository.compute_column_diff(a, b) is None


def test_compute_column_diff_flags_added_column() -> None:
    a = _make_cfg()
    b = _make_cfg(extra_col=True)
    diff = dataset_repository.compute_column_diff(a, b)
    assert diff is not None
    assert "+ department" in diff


def test_compute_column_diff_flags_changed_bound() -> None:
    a = _make_cfg(salary_max=200_000.0)
    b = _make_cfg(salary_max=250_000.0)
    diff = dataset_repository.compute_column_diff(a, b)
    assert diff is not None
    assert "~ salary" in diff


def test_compute_column_diff_ignores_description_only_change() -> None:
    """Description changes are safe metadata — they don't change DP semantics."""
    a = _make_cfg()
    b = _make_cfg()
    b.columns[0].description = "Updated description text"
    assert dataset_repository.compute_column_diff(a, b) is None


# ─── register() — happy paths and conflict path ─────────────────────────────


def test_register_brand_new_emits_dataset_registered() -> None:
    cfg = _make_cfg()
    outcome = dataset_repository.register(
        cfg, actor_tenant_id="t-test", actor_user_id="u-test"
    )
    assert outcome.event_type == "dataset_registered"
    assert outcome.column_diff is None
    assert outcome.was_archived is False

    entries, _ = audit_store.get_entries(
        limit=10, tenant_id="t-test", user_id="u-test"
    )
    assert any(e.event_type == "dataset_registered" for e in entries)
    assert any(e.dataset_id == cfg.dataset_id for e in entries)


def test_register_identical_columns_succeeds_without_force() -> None:
    """Same column set = safe upsert (e.g. swapping the parquet snapshot)."""
    cfg = _make_cfg()
    dataset_repository.register(cfg)
    outcome = dataset_repository.register(cfg)
    # Second pass: still treated as registered because diff is None.
    assert outcome.event_type == "dataset_registered"
    assert outcome.column_diff is None


def test_register_changed_columns_refuses_without_force() -> None:
    cfg_v1 = _make_cfg()
    dataset_repository.register(cfg_v1)
    cfg_v2 = _make_cfg(extra_col=True)

    with pytest.raises(dataset_repository.DatasetSchemaConflictError) as exc:
        dataset_repository.register(cfg_v2, force=False)
    assert "department" in exc.value.diff


def test_register_changed_columns_force_emits_replaced() -> None:
    cfg_v1 = _make_cfg()
    dataset_repository.register(cfg_v1, actor_user_id="u-admin")
    cfg_v2 = _make_cfg(salary_max=250_000.0)

    outcome = dataset_repository.register(
        cfg_v2, force=True, actor_user_id="u-admin"
    )
    assert outcome.event_type == "dataset_replaced"
    assert outcome.column_diff is not None and "salary" in outcome.column_diff

    # Default actor_tenant_id is "system" (the CLI runs as a service principal),
    # so audit entries land under that tenant.
    entries, _ = audit_store.get_entries(
        limit=10, tenant_id="system", user_id="u-admin"
    )
    assert any(e.event_type == "dataset_replaced" for e in entries)


# ─── archive() ──────────────────────────────────────────────────────────────


def test_archive_marks_existing_dataset() -> None:
    cfg = _make_cfg()
    dataset_repository.register(cfg)
    assert dataset_repository.get(cfg.dataset_id).archived_at is None

    archived = dataset_repository.archive(
        cfg.dataset_id, actor_user_id="u-admin"
    )
    assert archived is True
    refreshed = dataset_repository.get(cfg.dataset_id)
    assert refreshed is not None
    assert refreshed.archived_at is not None


def test_archive_emits_dataset_archived_audit() -> None:
    cfg = _make_cfg(dataset_id="archive_me")
    dataset_repository.register(cfg)
    dataset_repository.archive(cfg.dataset_id, actor_user_id="u-admin")

    entries, _ = audit_store.get_entries(
        limit=10, tenant_id="system", user_id="u-admin"
    )
    archived_events = [e for e in entries if e.event_type == "dataset_archived"]
    assert len(archived_events) == 1
    assert archived_events[0].dataset_id == "archive_me"


def test_archive_returns_false_for_unknown_dataset() -> None:
    assert dataset_repository.archive("never_existed") is False


def test_archive_returns_false_when_already_archived() -> None:
    cfg = _make_cfg()
    dataset_repository.register(cfg)
    assert dataset_repository.archive(cfg.dataset_id) is True
    # Second archive is a no-op.
    assert dataset_repository.archive(cfg.dataset_id) is False


def test_re_register_unarchives() -> None:
    """Re-registering an archived dataset clears archived_at."""
    cfg = _make_cfg()
    dataset_repository.register(cfg)
    dataset_repository.archive(cfg.dataset_id)
    assert dataset_repository.get(cfg.dataset_id).archived_at is not None

    outcome = dataset_repository.register(cfg)
    assert outcome.was_archived is True
    refreshed = dataset_repository.get(cfg.dataset_id)
    assert refreshed.archived_at is None


# ─── API filtering ──────────────────────────────────────────────────────────


def test_archived_datasets_hidden_from_list_endpoint(client: TestClient) -> None:
    cfg = _make_cfg(dataset_id="ghost_dataset")
    dataset_repository.register(cfg)

    # Visible while live.
    resp = client.get(
        "/v1/datasets",
        headers={"X-User-Id": "u", "X-Tenant-Id": "t", "X-Role": "ANALYST"},
    )
    assert resp.status_code == 200
    ids = {d["dataset_id"] for d in resp.json()["datasets"]}
    assert "ghost_dataset" in ids

    # Hidden after archive.
    dataset_repository.archive(cfg.dataset_id)
    resp = client.get(
        "/v1/datasets",
        headers={"X-User-Id": "u", "X-Tenant-Id": "t", "X-Role": "ANALYST"},
    )
    ids = {d["dataset_id"] for d in resp.json()["datasets"]}
    assert "ghost_dataset" not in ids


def test_archived_dataset_schema_returns_404(client: TestClient) -> None:
    cfg = _make_cfg(dataset_id="vanished")
    dataset_repository.register(cfg)
    dataset_repository.archive(cfg.dataset_id)

    resp = client.get(
        "/v1/datasets/vanished/schema",
        headers={"X-User-Id": "u", "X-Tenant-Id": "t", "X-Role": "ANALYST"},
    )
    assert resp.status_code == 404
