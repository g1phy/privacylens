# Dataset Onboarding

Before Phase 2.9 the dataset registry lived in Python source
(`app/core/dataset_registry.py`). Adding a dataset required a code change
and a redeploy. Now the registry is two Postgres tables — `datasets` and
`dataset_columns` — and new datasets can be registered without touching
the codebase.

## What's in the DB

- **`datasets`** — one row per dataset: `dataset_id` (PK), `display_name`,
  `description`, `parquet_path`, `table_name` (unique — used as the DuckDB
  view name), `row_count_approx`, `epsilon_budget_total`, `min_group_size`,
  and `allowed_aggregations` (JSONB array).
- **`dataset_columns`** — one row per column: `(dataset_id, name)` unique,
  plus `type` (`numeric` | `integer` | `categorical` | `text`),
  `configured_min` / `configured_max` (required for numeric & integer —
  used by the DP pipeline to clamp sensitivity), `default_sensitivity`,
  `forbidden` (block aggregations on this column), optional
  `categories` (for categorical columns), and a `position` for ordering.

Both tables are created by the `0003_dataset_registry` migration.

## The in-code demo dataset still works

`EMPLOYEES_DEMO` is still declared in `app/core/dataset_registry.py` as
the canonical dev example. On startup, if `STORAGE_BACKEND=db` and the
`datasets` table is empty, the repository bootstraps `EMPLOYEES_DEMO`
into Postgres so existing local setups keep working after
`alembic upgrade head`. In `STORAGE_BACKEND=memory` mode (tests) the
hardcoded config **is** the registry — no DB contact is made.

## Registering a new dataset

Write a JSON config, then run the admin script. Example config
(`my_dataset.json`):

```json
{
  "dataset_id": "salaries_eu",
  "display_name": "EU salary survey 2024",
  "description": "Anonymized salary survey, 4 countries.",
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
```

Register it:

```bash
cd packages/backend
# Dry-run: validate config + bounds, but don't persist.
python -m scripts.register_dataset ./my_dataset.json --dry-run

# Commit the registration.
python -m scripts.register_dataset ./my_dataset.json
```

`parquet_path` is resolved the same way as for the demo dataset:
`DATA_DIR` env var first, then the repo root, then the current working
directory.

## Bounds validation

This is the load-bearing part of the onboarding flow.

The DP pipeline clamps numeric columns to their `[configured_min,
configured_max]` before computing Laplace sensitivity. If the configured
bounds don't contain the data, rows outside the interval get clipped at
query time, **and the sensitivity advertised to the privacy accountant is
a lie — the DP guarantee degrades silently.**

So every registration scans the target Parquet file with DuckDB:

1. For each numeric/integer column with configured bounds, compute
   `MIN` / `MAX` / null count.
2. Compare against `configured_min` / `configured_max`.
3. Default: **fail registration** (`BoundsViolationError`, exit code 2)
   if any column has observed values outside its configured range.
4. Override with `--force`: the script logs the violations and registers
   the dataset anyway. Only use this when you've deliberately chosen
   tighter bounds than the data range (e.g. to cap an outlier-heavy
   salary column at €250k — outliers get clipped, and that's the point).
5. `--skip-bounds-check` avoids the Parquet scan entirely. Not
   recommended — you lose the main defense against mis-configured DP.

The same validator is exported as
`app.core.dataset_bounds.validate_bounds(cfg, force=False)` for
programmatic use.

## After registration

The script writes to the DB, but the running backend still holds a
cached `DatasetConfig` snapshot in memory. Pick up the change with
**either**:

- a backend restart (simplest — lifespan rebuilds the DuckDB view for
  the new dataset), or
- an in-process `dataset_repository.reload()` call (only useful if you
  wire it into an admin endpoint — not exposed in this phase).

In production, run the script in a one-off container / pod that shares
`DATABASE_URL` with the backend, then roll the backend deployment.

## Updating an existing dataset

`register_dataset.py` is idempotent — re-running with the same
`dataset_id` upserts the dataset row and **replaces the entire column
set**. If you only want to relax bounds on one column, regenerate the
full JSON and re-register. This is deliberately coarse: swapping
individual column bounds mid-flight can break in-flight queries that
parsed an older schema.

## Removing a dataset

Not exposed in the CLI in this phase. If you absolutely need it, delete
directly:

```sql
DELETE FROM datasets WHERE dataset_id = 'salaries_eu';
-- dataset_columns is removed via ON DELETE CASCADE
```

Epsilon-ledger rows and audit entries for that dataset stay — they're
historical records and should not be retroactively purged.
