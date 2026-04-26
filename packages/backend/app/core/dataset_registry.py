"""
Dataset registry — thin compatibility shim over :mod:`app.core.dataset_repository`.

In Phase 2a–2c this module held a hardcoded ``DATASETS`` dict. As of
Phase 2.9 the source of truth lives in PostgreSQL (tables ``datasets`` and
``dataset_columns``). This module re-exports the same names callers already
import — ``DATASETS``, ``ColumnConfig``, ``DatasetConfig``, ``EMPLOYEES_DEMO``,
and the three Pydantic converters — but ``DATASETS`` is now a thin
dict-like proxy that delegates every lookup to the repository.

The proxy is deliberately minimal: only the methods currently used by the
call sites (``get`` / ``__getitem__`` / ``__contains__`` / ``items`` /
``values`` / ``keys`` / ``__iter__`` / ``__len__``). Writes go through
:mod:`app.core.dataset_repository` directly.

``EMPLOYEES_DEMO`` is still declared here as the in-code default. In
``STORAGE_BACKEND=memory`` mode it is the entire registry. In
``STORAGE_BACKEND=db`` mode the repository bootstraps it into the
``datasets`` table the first time the table is queried and empty, so
existing local/CI setups keep working after the 0003 migration without a
manual registration step.
"""
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

from app.models.schemas import (
    ColumnDefinition,
    DatasetSchemaResponse,
    DatasetSummary,
)

logger = logging.getLogger(__name__)


# ─── Internal config types (not exposed via API) ──────────────────────────────


@dataclass
class ColumnConfig:
    name: str
    type: str  # "numeric", "categorical", "integer", "text"
    configured_min: Optional[float] = None
    configured_max: Optional[float] = None
    default_sensitivity: Optional[float] = None
    forbidden: bool = False
    description: str = ""
    categories: Optional[list[str]] = None


@dataclass
class DatasetConfig:
    dataset_id: str
    display_name: str
    description: str
    parquet_path: str          # path relative to the repo root
    table_name: str            # DuckDB view name (must be a valid SQL identifier)
    row_count_approx: int
    epsilon_budget_total: float
    min_group_size: int
    allowed_aggregations: list[str]
    columns: list[ColumnConfig] = field(default_factory=list)
    # Soft-delete marker. ``None`` = live; any timestamp = archived. The
    # API layer filters archived rows out of ``GET /v1/datasets`` and
    # returns 404 from the schema endpoint, but the row is preserved so
    # historical audit entries that reference the dataset still resolve.
    archived_at: Optional[datetime] = None

    def get_data_path(self) -> Path:
        """Resolve the absolute path to the parquet file.

        Resolution order:
        1. ``parquet_path`` as-is if it is already absolute and exists.
        2. DATA_DIR environment variable (set in Docker / CI).
        3. Five levels up from this file (repo root / privacylens/data/).
        4. Current working directory / data/ (fallback).
        """
        explicit = Path(self.parquet_path)
        if explicit.is_absolute() and explicit.exists():
            return explicit

        if "DATA_DIR" in os.environ:
            data_dir = Path(os.environ["DATA_DIR"])
            candidate = data_dir / Path(self.parquet_path).name
            if candidate.exists():
                return candidate
            candidate2 = data_dir / self.parquet_path
            if candidate2.exists():
                return candidate2

        parents = Path(__file__).resolve().parents
        if len(parents) > 4:
            local = parents[4] / self.parquet_path
            if local.exists():
                return local

        cwd_path = Path.cwd() / self.parquet_path
        if cwd_path.exists():
            return cwd_path

        raise FileNotFoundError(
            f"Parquet file '{self.parquet_path}' not found. "
            f"Run: python data/generate_demo.py"
        )


# ─── Demo dataset (bootstrapped into DB on first read) ────────────────────────

EMPLOYEES_DEMO = DatasetConfig(
    dataset_id="employees_demo",
    display_name="Employees Demo",
    description=(
        "Synthetic payroll data — 15,000 employees across 6 departments "
        "and 3 years (2022–2024). Fixed seed, suitable for repeatable demos."
    ),
    parquet_path="data/employees_demo.parquet",
    table_name="employees",
    row_count_approx=15_000,
    epsilon_budget_total=10.0,
    min_group_size=5,
    allowed_aggregations=["count", "sum", "mean", "histogram", "median", "quantile"],
    columns=[
        ColumnConfig(
            name="employee_id",
            type="integer",
            configured_min=1.0,
            configured_max=15_000.0,
            default_sensitivity=14_999.0,
            forbidden=False,
            description="Employee primary key — use as a COUNT target only",
        ),
        ColumnConfig(
            name="department",
            type="categorical",
            categories=["Engineering", "Marketing", "HR", "Finance", "Design", "Legal"],
            forbidden=False,
            description="Organisational department — main GROUP BY dimension",
        ),
        ColumnConfig(
            name="salary",
            type="numeric",
            configured_min=35_000.0,
            configured_max=220_000.0,
            default_sensitivity=185_000.0,
            forbidden=False,
            description="Annual base salary (USD)",
        ),
        ColumnConfig(
            name="age",
            type="integer",
            configured_min=22.0,
            configured_max=65.0,
            default_sensitivity=43.0,
            forbidden=False,
            description="Employee age (years)",
        ),
        ColumnConfig(
            name="year",
            type="integer",
            configured_min=2022.0,
            configured_max=2024.0,
            default_sensitivity=2.0,
            forbidden=False,
            description="Year dimension (2022, 2023, 2024) — use as WHERE filter",
        ),
        ColumnConfig(
            name="tenure_years",
            type="numeric",
            configured_min=0.0,
            configured_max=25.0,
            default_sensitivity=25.0,
            forbidden=False,
            description="Years at the company",
        ),
        ColumnConfig(
            name="gender",
            type="categorical",
            categories=["M", "F", "Other"],
            forbidden=False,
            description="Self-reported gender",
        ),
        ColumnConfig(
            name="location",
            type="categorical",
            categories=["New York", "San Francisco", "Chicago", "Austin"],
            forbidden=False,
            description="Office location — use as GROUP BY or WHERE dimension",
        ),
    ],
)


# ─── Registry proxy ──────────────────────────────────────────────────────────
# Every read goes through the repository; the proxy keeps the call-site API
# (``DATASETS.get(x)`` / ``DATASETS.values()`` / ``for _, cfg in DATASETS.items()``)
# identical so the migration is a drop-in.


class _RegistryProxy:
    """Dict-like read-through proxy over :mod:`app.core.dataset_repository`.

    Only the methods actually used by the existing call sites are exposed.
    Writes (``upsert`` / ``delete``) must go through ``dataset_repository``
    directly — the proxy is intentionally read-only.
    """

    def _snapshot(self) -> dict[str, DatasetConfig]:
        from app.core import dataset_repository

        return dataset_repository.all()

    def get(self, dataset_id: str, default=None) -> Optional[DatasetConfig]:
        from app.core import dataset_repository

        result = dataset_repository.get(dataset_id)
        return result if result is not None else default

    def __getitem__(self, dataset_id: str) -> DatasetConfig:
        from app.core import dataset_repository

        result = dataset_repository.get(dataset_id)
        if result is None:
            raise KeyError(dataset_id)
        return result

    def __contains__(self, dataset_id: object) -> bool:
        if not isinstance(dataset_id, str):
            return False
        from app.core import dataset_repository

        return dataset_repository.exists(dataset_id)

    def __iter__(self) -> Iterator[str]:
        return iter(self._snapshot())

    def __len__(self) -> int:
        return len(self._snapshot())

    def keys(self):
        return self._snapshot().keys()

    def values(self):
        return self._snapshot().values()

    def items(self):
        return self._snapshot().items()


DATASETS = _RegistryProxy()


# ─── Conversion helpers ───────────────────────────────────────────────────────


def to_dataset_summary(cfg: DatasetConfig) -> DatasetSummary:
    return DatasetSummary(
        dataset_id=cfg.dataset_id,
        display_name=cfg.display_name,
        description=cfg.description,
        row_count_approx=cfg.row_count_approx,
        allowed_aggregations=cfg.allowed_aggregations,  # type: ignore[arg-type]
        epsilon_budget_total=cfg.epsilon_budget_total,
        min_group_size=cfg.min_group_size,
    )


def to_column_definition(col: ColumnConfig) -> ColumnDefinition:
    return ColumnDefinition(
        name=col.name,
        type=col.type,
        configured_min=col.configured_min,
        configured_max=col.configured_max,
        default_sensitivity=col.default_sensitivity,
        forbidden=col.forbidden,
        description=col.description,
        categories=col.categories,
    )


def get_dataset_schema_response(cfg: DatasetConfig) -> DatasetSchemaResponse:
    return DatasetSchemaResponse(
        dataset_id=cfg.dataset_id,
        table_name=cfg.table_name,
        columns=[to_column_definition(c) for c in cfg.columns],
        allowed_aggregations=cfg.allowed_aggregations,  # type: ignore[arg-type]
        min_group_size=cfg.min_group_size,
    )
