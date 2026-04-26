"""
Bounds validation for dataset registration.

The DP pipeline clamps numeric columns to their configured ``[min, max]``
before computing Laplace sensitivity (see
:mod:`app.core.dp_engine.sensitivity` and
:mod:`app.core.query.rewriter`). If the configured bounds don't actually
contain the data, rows outside the interval are clipped at query time,
and the sensitivity we advertise to the privacy accountant is a lie — the
formal DP guarantee degrades silently.

To avoid that class of error, every dataset registration runs this
validator against the live Parquet file. The validator:

1. Uses DuckDB to compute ``MIN(col)`` / ``MAX(col)`` / a NULL count for
   every numeric/integer column that has configured bounds. We scan the
   whole file by default — the demo dataset is tiny and real onboarding
   happens rarely.
2. Compares observed extremes against configured bounds.
3. Returns a structured :class:`BoundsReport` so the caller can decide
   whether to fail or to warn-and-proceed.

Safe default (``force=False``): the validator raises
:class:`BoundsViolationError` if any observed value lies outside the
configured range for a non-forbidden column.

Override (``force=True``): the caller takes responsibility for registering
anyway; the report's ``violations`` list is still returned so the caller
can log / surface the discrepancy.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

if TYPE_CHECKING:
    from app.core.dataset_registry import ColumnConfig, DatasetConfig

logger = logging.getLogger(__name__)


# Column types that carry a [min, max] clipping contract.
_NUMERIC_TYPES = {"numeric", "integer"}


class BoundsViolationError(ValueError):
    """Raised when observed data lies outside the configured bounds."""


@dataclass
class ColumnBoundsCheck:
    name: str
    configured_min: float | None
    configured_max: float | None
    observed_min: float | None
    observed_max: float | None
    null_count: int
    row_count: int
    violations: list[str]  # human-readable reasons; empty => column is ok


@dataclass
class BoundsReport:
    dataset_id: str
    parquet_path: str
    total_rows: int
    columns: list[ColumnBoundsCheck]

    @property
    def violations(self) -> list[str]:
        out: list[str] = []
        for c in self.columns:
            out.extend(c.violations)
        return out

    @property
    def ok(self) -> bool:
        return not self.violations

    def summary(self) -> str:
        if self.ok:
            return (
                f"bounds ok — dataset='{self.dataset_id}' rows={self.total_rows} "
                f"columns_checked={len(self.columns)}"
            )
        lines = [
            f"bounds FAILED for dataset='{self.dataset_id}' "
            f"({len(self.violations)} issue(s)):"
        ]
        for v in self.violations:
            lines.append(f"  - {v}")
        return "\n".join(lines)


def _checkable_columns(cfg: "DatasetConfig") -> list["ColumnConfig"]:
    return [
        c
        for c in cfg.columns
        if c.type in _NUMERIC_TYPES
        and c.configured_min is not None
        and c.configured_max is not None
    ]


def validate_bounds(
    cfg: "DatasetConfig",
    *,
    parquet_path: Path | None = None,
    force: bool = False,
) -> BoundsReport:
    """Scan the Parquet file and verify configured bounds.

    :param cfg: dataset configuration to check.
    :param parquet_path: override for the resolved file path (defaults to
        ``cfg.get_data_path()``).
    :param force: if True, return the report even when violations exist.
        If False (default), raise :class:`BoundsViolationError` on any
        violation.

    :raises FileNotFoundError: the Parquet file cannot be resolved.
    :raises BoundsViolationError: observed data is outside configured
        bounds and ``force`` is False.
    """
    path = parquet_path or cfg.get_data_path()
    path = Path(path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Parquet file not found: {path}")

    columns = _checkable_columns(cfg)
    report = BoundsReport(
        dataset_id=cfg.dataset_id,
        parquet_path=str(path),
        total_rows=0,
        columns=[],
    )

    # Use a one-shot in-memory DuckDB connection rather than the shared one —
    # registration may run at import time / in scripts, before the FastAPI
    # lifespan has registered any views, and we don't want to leak state.
    conn = duckdb.connect(":memory:")
    try:
        total_rows = conn.execute(
            "SELECT COUNT(*) FROM read_parquet(?)", [str(path)]
        ).fetchone()[0]
        report.total_rows = int(total_rows)

        if not columns:
            return report

        # Build a single SELECT that computes min/max/null-count for every
        # column at once. One scan, one commit.
        select_parts: list[str] = []
        for col in columns:
            qn = col.name.replace('"', '""')
            select_parts.append(f'MIN("{qn}") AS "min__{col.name}"')
            select_parts.append(f'MAX("{qn}") AS "max__{col.name}"')
            select_parts.append(
                f'SUM(CASE WHEN "{qn}" IS NULL THEN 1 ELSE 0 END) AS "nulls__{col.name}"'
            )
        sql = f"SELECT {', '.join(select_parts)} FROM read_parquet(?)"
        row = conn.execute(sql, [str(path)]).fetchone()
        cols_meta = conn.execute(sql, [str(path)]).description
        agg = {cols_meta[i][0]: row[i] for i in range(len(cols_meta))}
    finally:
        conn.close()

    for col in columns:
        raw_min = agg.get(f"min__{col.name}")
        raw_max = agg.get(f"max__{col.name}")
        obs_min = float(raw_min) if raw_min is not None else None
        obs_max = float(raw_max) if raw_max is not None else None
        null_count = int(agg.get(f"nulls__{col.name}") or 0)
        violations: list[str] = []

        if obs_min is None or obs_max is None:
            # Column is entirely null — configured bounds can't be
            # contradicted but the dataset is likely misconfigured. Flag it
            # as a soft warning so operators can notice.
            violations.append(
                f"column '{col.name}' is entirely NULL in {path.name} "
                f"({null_count}/{report.total_rows} rows)"
            )
        else:
            if obs_min < col.configured_min:  # type: ignore[operator]
                violations.append(
                    f"column '{col.name}': observed_min={obs_min} < "
                    f"configured_min={col.configured_min}"
                )
            if obs_max > col.configured_max:  # type: ignore[operator]
                violations.append(
                    f"column '{col.name}': observed_max={obs_max} > "
                    f"configured_max={col.configured_max}"
                )

        report.columns.append(
            ColumnBoundsCheck(
                name=col.name,
                configured_min=col.configured_min,
                configured_max=col.configured_max,
                observed_min=obs_min,
                observed_max=obs_max,
                null_count=null_count,
                row_count=report.total_rows,
                violations=violations,
            )
        )

    if report.violations and not force:
        raise BoundsViolationError(report.summary())
    if report.violations:
        logger.warning(
            "dataset '%s': bounds violations accepted via force=True\n%s",
            cfg.dataset_id,
            report.summary(),
        )
    return report
