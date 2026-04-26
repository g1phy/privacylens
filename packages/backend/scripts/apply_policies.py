"""
Apply a governance policy seed file (Phase 3f).

Usage:
    python -m scripts.apply_policies <policies.json> [--dry-run] [--replace]

Config format (JSON):

    {
      "column_policies": [
        {
          "dataset_id": "employees_demo",
          "role": "ANALYST",
          "column_name": "salary",
          "allow": true,
          "max_epsilon_per_query": 2.0
        },
        ...
      ],
      "role_daily_quotas": [
        {
          "dataset_id": "employees_demo",
          "role": "ANALYST",
          "daily_epsilon": 5.0
        },
        ...
      ]
    }

Behavior:
  * Parses the config and validates every row against the same Pydantic-
    style invariants the Python layer enforces (role ∈ {ADMIN, ANALYST,
    AUDITOR}; max_epsilon_per_query > 0 or null; daily_epsilon >= 0).
  * Unless --dry-run, upserts every row into ``column_policies`` and
    ``role_daily_quotas``.
  * --replace wipes both tables first so the file becomes the sole
    source of truth. Without --replace, existing rows that don't appear
    in the file are LEFT IN PLACE.

Safe defaults:
  * Malformed entries fail the whole apply — we never partially-seed
    (a half-applied governance ruleset would be worse than none).
  * --replace is opt-in — the default additive mode avoids surprising
    an operator who only wanted to add one row.

Exit codes:
  0 — applied (or dry-run succeeded)
  1 — CLI usage error / malformed config
  3 — persistence failed
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import governance
from app.core.governance import ColumnPolicySpec, RoleDailyQuotaSpec

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("apply_policies")


def _parse_column_rows(rows: list[dict]) -> list[ColumnPolicySpec]:
    out: list[ColumnPolicySpec] = []
    for i, raw in enumerate(rows):
        for required in ("dataset_id", "role", "column_name"):
            if required not in raw:
                raise ValueError(
                    f"column_policies[{i}] is missing required field "
                    f"'{required}': {raw}"
                )
        cap = raw.get("max_epsilon_per_query")
        out.append(
            ColumnPolicySpec(
                dataset_id=str(raw["dataset_id"]),
                role=str(raw["role"]).upper(),
                column_name=str(raw["column_name"]),
                allow=bool(raw.get("allow", True)),
                max_epsilon_per_query=(float(cap) if cap is not None else None),
            )
        )
    return out


def _parse_quota_rows(rows: list[dict]) -> list[RoleDailyQuotaSpec]:
    out: list[RoleDailyQuotaSpec] = []
    for i, raw in enumerate(rows):
        for required in ("dataset_id", "role", "daily_epsilon"):
            if required not in raw:
                raise ValueError(
                    f"role_daily_quotas[{i}] is missing required field "
                    f"'{required}': {raw}"
                )
        out.append(
            RoleDailyQuotaSpec(
                dataset_id=str(raw["dataset_id"]),
                role=str(raw["role"]).upper(),
                daily_epsilon=float(raw["daily_epsilon"]),
            )
        )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply governance policy seed file to the running DB.",
    )
    parser.add_argument("config", help="Path to the policies JSON file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print the plan without writing to the DB.",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help=(
            "Wipe existing column_policies + role_daily_quotas rows "
            "before applying. The file becomes the sole source of truth."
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
        col_rows = _parse_column_rows(raw.get("column_policies") or [])
        quota_rows = _parse_quota_rows(raw.get("role_daily_quotas") or [])
    except ValueError as exc:
        logger.error("config error: %s", exc)
        return 1

    logger.info(
        "parsed %d column_policies, %d role_daily_quotas",
        len(col_rows),
        len(quota_rows),
    )
    for c in col_rows:
        logger.info(
            "  column: %s/%s/%s allow=%s max_eps_per_query=%s",
            c.dataset_id, c.role, c.column_name,
            c.allow, c.max_epsilon_per_query,
        )
    for q in quota_rows:
        logger.info(
            "  quota: %s/%s daily=%.6f",
            q.dataset_id, q.role, q.daily_epsilon,
        )

    if args.dry_run:
        logger.info("dry-run: not writing to the DB")
        return 0

    try:
        if args.replace:
            logger.warning(
                "--replace: wiping existing column_policies + "
                "role_daily_quotas before apply"
            )
            governance.reset_for_testing()
        for c in col_rows:
            governance.upsert_column_policy(c)
        for q in quota_rows:
            governance.upsert_role_daily_quota(q)
    except Exception as exc:
        logger.exception("failed to apply policies: %s", exc)
        return 3

    logger.info(
        "applied %d column policies + %d role daily quotas",
        len(col_rows), len(quota_rows),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
