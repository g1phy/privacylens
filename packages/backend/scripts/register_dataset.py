"""
Register, update, or archive a dataset in the DB-backed registry.

Usage:
    python -m scripts.register_dataset <config.json> [--force] \\
        [--skip-bounds-check] [--dry-run] [--archive]

Config format (JSON):

    {
      "dataset_id": "salaries_eu",
      "display_name": "EU salary survey 2024",
      "description": "...",
      "parquet_path": "data/salaries_eu.parquet",
      "table_name": "salaries_eu",
      "row_count_approx": 42000,
      "epsilon_budget_total": 5.0,
      "min_group_size": 10,
      "allowed_aggregations": ["count", "sum", "mean", "histogram"],
      "columns": [
        {
          "name": "salary",
          "type": "numeric",
          "configured_min": 20000,
          "configured_max": 250000,
          "default_sensitivity": 230000,
          "forbidden": false,
          "description": "Annual base salary (EUR)"
        },
        {
          "name": "country",
          "type": "categorical",
          "categories": ["DE", "FR", "NL", "ES"],
          "description": "Country ISO-2"
        }
      ]
    }

Behavior:
  1. Parse the config into a DatasetConfig.
  2. Unless --skip-bounds-check, run ``validate_bounds`` against the
     Parquet file. Out-of-range observations fail the registration.
  3. Existence + diff check:
       * brand-new dataset_id  → audit event ``dataset_registered``
       * existing, identical column set → safe upsert (e.g. swap parquet)
       * existing, column set differs → REFUSE without ``--force``
                                          → audit ``dataset_replaced`` with --force
  4. Unless --dry-run, upsert the dataset into the ``datasets`` /
     ``dataset_columns`` tables and invalidate the in-process cache.
  5. Print a structured registration receipt to stdout.

``--archive`` is the alternate path. It marks the dataset's
``archived_at`` to ``now()`` (the row is preserved for historical audit
lookups) and emits a ``dataset_archived`` audit event. Re-running
without ``--archive`` un-archives the dataset.

Exit codes:
  0 — registered / archived (or dry-run succeeded)
  1 — CLI usage error
  2 — bounds validation failed (re-run with --force to override)
  3 — persistence failed (DB error, duplicate table_name, etc.)
  4 — column-set conflict (re-run with --force to overwrite)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

# Allow running as a script from the backend package root
# (``python scripts/register_dataset.py ...``) or as a module
# (``python -m scripts.register_dataset``).
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import dataset_repository
from app.core.dataset_bounds import BoundsViolationError, validate_bounds
from app.core.dataset_registry import ColumnConfig, DatasetConfig

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
logger = logging.getLogger("register_dataset")


_REQUIRED_TOP_FIELDS = {
    "dataset_id",
    "display_name",
    "parquet_path",
    "table_name",
    "allowed_aggregations",
    "columns",
}
_VALID_COL_TYPES = {"numeric", "integer", "categorical", "text"}


def _parse_column(raw: dict) -> ColumnConfig:
    if "name" not in raw or "type" not in raw:
        raise ValueError(f"column entry is missing 'name' or 'type': {raw}")
    col_type = raw["type"]
    if col_type not in _VALID_COL_TYPES:
        raise ValueError(
            f"column '{raw['name']}': type '{col_type}' must be one of "
            f"{sorted(_VALID_COL_TYPES)}"
        )
    if col_type in {"numeric", "integer"}:
        cmin = raw.get("configured_min")
        cmax = raw.get("configured_max")
        if cmin is None or cmax is None:
            raise ValueError(
                f"column '{raw['name']}' (type={col_type}) requires both "
                f"'configured_min' and 'configured_max' for DP clipping"
            )
        if float(cmin) >= float(cmax):
            raise ValueError(
                f"column '{raw['name']}': configured_min ({cmin}) must be "
                f"strictly less than configured_max ({cmax})"
            )
    return ColumnConfig(
        name=str(raw["name"]),
        type=col_type,
        configured_min=(
            float(raw["configured_min"]) if raw.get("configured_min") is not None else None
        ),
        configured_max=(
            float(raw["configured_max"]) if raw.get("configured_max") is not None else None
        ),
        default_sensitivity=(
            float(raw["default_sensitivity"])
            if raw.get("default_sensitivity") is not None
            else None
        ),
        forbidden=bool(raw.get("forbidden", False)),
        description=str(raw.get("description", "") or ""),
        categories=(list(raw["categories"]) if raw.get("categories") is not None else None),
    )


def parse_config(raw: dict) -> DatasetConfig:
    missing = _REQUIRED_TOP_FIELDS - raw.keys()
    if missing:
        raise ValueError(f"config missing required fields: {sorted(missing)}")
    if not isinstance(raw["columns"], list) or not raw["columns"]:
        raise ValueError("'columns' must be a non-empty array")
    if not isinstance(raw["allowed_aggregations"], list) or not raw["allowed_aggregations"]:
        raise ValueError("'allowed_aggregations' must be a non-empty array")

    columns = [_parse_column(c) for c in raw["columns"]]
    names = [c.name for c in columns]
    if len(names) != len(set(names)):
        raise ValueError(f"duplicate column names in config: {names}")

    return DatasetConfig(
        dataset_id=str(raw["dataset_id"]),
        display_name=str(raw["display_name"]),
        description=str(raw.get("description", "") or ""),
        parquet_path=str(raw["parquet_path"]),
        table_name=str(raw["table_name"]),
        row_count_approx=int(raw.get("row_count_approx", 0) or 0),
        epsilon_budget_total=float(raw.get("epsilon_budget_total", 10.0)),
        min_group_size=int(raw.get("min_group_size", 5)),
        allowed_aggregations=[str(a) for a in raw["allowed_aggregations"]],
        columns=columns,
    )


def _print_receipt(
    cfg: DatasetConfig,
    outcome: dataset_repository.RegistrationOutcome,
    bounds_summary: str,
) -> None:
    """Render the human-readable registration receipt to stdout.

    Mirrored by the audit event written via the repository; this is the
    paper trail an admin pastes into a deploy log.
    """
    numeric = sum(1 for c in cfg.columns if c.type in {"numeric", "integer"})
    categorical = sum(1 for c in cfg.columns if c.type == "categorical")
    text_cols = sum(1 for c in cfg.columns if c.type == "text")
    verb = (
        "Replaced (column set changed)"
        if outcome.event_type == "dataset_replaced"
        else "Re-registered (un-archived)"
        if outcome.was_archived
        else "Registered"
    )
    print(f"\n✓ {verb}: {cfg.dataset_id}")
    print(f"  table_name:        {cfg.table_name}")
    print(f"  rows (approx):     {cfg.row_count_approx:,}")
    print(
        f"  columns:           {len(cfg.columns)}  "
        f"({numeric} numeric/integer, {categorical} categorical, {text_cols} text)"
    )
    print(f"  bounds check:      {bounds_summary}")
    print(f"  ε budget:          {cfg.epsilon_budget_total:g}")
    print(f"  min group size:    {cfg.min_group_size}")
    print(f"  allowed aggs:      {', '.join(cfg.allowed_aggregations)}")
    print(f"  audit event:       {outcome.event_type}")
    if outcome.column_diff:
        print(f"  column diff:\n{outcome.column_diff}")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Register, update, or archive a dataset in the PrivacyLens "
            "registry. Every successful invocation writes an audit event."
        ),
    )
    parser.add_argument("config", help="Path to the dataset config JSON file")
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Override (a) bounds-validation violations and (b) refusal to "
            "replace a dataset whose column set differs from the persisted one."
        ),
    )
    parser.add_argument(
        "--skip-bounds-check",
        action="store_true",
        help="Skip scanning the Parquet file entirely (not recommended).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print the plan without writing to the DB.",
    )
    parser.add_argument(
        "--archive",
        action="store_true",
        help=(
            "Soft-delete the dataset named in the config (sets archived_at "
            "to now). Hides it from the API; preserves the row for audit."
        ),
    )
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    if not config_path.exists():
        logger.error("config file not found: %s", config_path)
        return 1

    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        logger.error("invalid JSON in %s: %s", config_path, exc)
        return 1

    try:
        cfg = parse_config(raw)
    except ValueError as exc:
        logger.error("config error: %s", exc)
        return 1

    # ── Archive path ────────────────────────────────────────────────────────
    if args.archive:
        if args.dry_run:
            logger.info(
                "dry-run: would archive dataset_id=%s (no DB write)",
                cfg.dataset_id,
            )
            return 0
        archived = dataset_repository.archive(cfg.dataset_id)
        if not archived:
            logger.error(
                "dataset '%s' not found or already archived; nothing to do",
                cfg.dataset_id,
            )
            return 1
        print(f"\n✓ Archived: {cfg.dataset_id}")
        print("  (row preserved for historical audit; re-register to restore)\n")
        return 0

    # ── Register / replace path ─────────────────────────────────────────────
    logger.info(
        "parsed dataset_id=%s table_name=%s columns=%d allowed_aggs=%s",
        cfg.dataset_id,
        cfg.table_name,
        len(cfg.columns),
        cfg.allowed_aggregations,
    )

    bounds_summary = "skipped"
    if not args.skip_bounds_check:
        try:
            report = validate_bounds(cfg, force=args.force)
        except FileNotFoundError as exc:
            logger.error("parquet file missing: %s", exc)
            return 2
        except BoundsViolationError as exc:
            logger.error("bounds validation failed:\n%s", exc)
            logger.error(
                "re-run with --force to register anyway (DP guarantees will "
                "depend on the bounds you chose), or fix the Parquet file / "
                "config and retry.",
            )
            return 2
        bounds_summary = report.summary()
        logger.info(bounds_summary)
    else:
        logger.warning(
            "skipping bounds validation — DP guarantees rely on the bounds "
            "you configured actually containing the data",
        )

    if args.dry_run:
        logger.info("dry-run: not writing to the registry")
        return 0

    try:
        outcome = dataset_repository.register(cfg, force=args.force)
    except dataset_repository.DatasetSchemaConflictError as exc:
        # Refuse silent replacement; print the diff and instruct the
        # operator. Exit code 4 is distinct from generic persistence
        # failures so callers can detect this case programmatically.
        logger.error(
            "refusing to replace '%s' silently — column set differs:\n%s",
            exc.dataset_id,
            exc.diff,
        )
        logger.error("re-run with --force after reviewing the diff above.")
        return 4
    except Exception as exc:
        logger.exception("failed to persist dataset: %s", exc)
        return 3

    _print_receipt(cfg, outcome, bounds_summary)
    logger.info(
        "registered dataset '%s' (restart the backend or call "
        "dataset_repository.reload() so the running process picks up the "
        "new DuckDB view).",
        cfg.dataset_id,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
