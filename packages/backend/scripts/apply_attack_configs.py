"""
Apply a per-dataset attack-detection tuning file (Phase 3g).

Usage:
    python -m scripts.apply_attack_configs <configs.json> [--dry-run] [--replace]

Config format (JSON):

    {
      "dataset_configs": [
        {
          "dataset_id": "employees_demo",
          "similarity_threshold": 0.75,
          "probing_adjacency_threshold": 3,
          "critical_escalation_threshold": 6,
          "lookback_window": 20,
          "lookback_seconds": 3600,
          "cross_user_enabled": true,
          "cross_user_severity": "warning"
        }
      ]
    }

Every field below ``dataset_id`` is optional; defaults match
:data:`app.core.attack.detector_config.DEFAULT_CONFIG`.

Behavior:
  * Parses + clamps every row through
    :class:`AttackDetectorConfig.__post_init__` (same validation
    as the DB CHECK constraints). Invalid severities fall back to
    ``'warning'`` with a warning log.
  * Unless --dry-run, upserts each row into
    ``dataset_attack_configs``.
  * --replace wipes the table first so the file becomes the sole
    source of truth. Without --replace, existing rows not in the
    file are LEFT IN PLACE (additive mode).

Safe defaults:
  * Malformed entries fail the whole apply — we never partially-seed
    (a half-applied detector config is worse than none).
  * --replace is opt-in.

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

from app.core.attack import detector_config
from app.core.attack.detector_config import AttackDetectorConfig

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("apply_attack_configs")


def _parse_rows(rows: list[dict]) -> list[AttackDetectorConfig]:
    out: list[AttackDetectorConfig] = []
    for i, raw in enumerate(rows):
        if "dataset_id" not in raw:
            raise ValueError(
                f"dataset_configs[{i}] is missing required field "
                f"'dataset_id': {raw}"
            )
        out.append(
            AttackDetectorConfig(
                dataset_id=str(raw["dataset_id"]),
                similarity_threshold=float(raw.get("similarity_threshold", 0.75)),
                probing_adjacency_threshold=int(
                    raw.get("probing_adjacency_threshold", 3)
                ),
                critical_escalation_threshold=int(
                    raw.get("critical_escalation_threshold", 6)
                ),
                lookback_window=int(raw.get("lookback_window", 20)),
                lookback_seconds=int(raw.get("lookback_seconds", 3600)),
                cross_user_enabled=bool(raw.get("cross_user_enabled", True)),
                cross_user_severity=str(raw.get("cross_user_severity", "warning")),
            )
        )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply per-dataset attack-detection configs to the DB.",
    )
    parser.add_argument("config", help="Path to the configs JSON file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print the plan without writing to the DB.",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help=(
            "Wipe existing dataset_attack_configs rows before applying. "
            "The file becomes the sole source of truth."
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
        configs = _parse_rows(raw.get("dataset_configs") or [])
    except ValueError as exc:
        logger.error("config error: %s", exc)
        return 1

    logger.info("parsed %d dataset_configs", len(configs))
    for c in configs:
        logger.info(
            "  dataset=%s sim>=%.3f probe>=%d crit>=%d window=%d "
            "lookback=%ds cross_user=%s cross_user_severity=%s",
            c.dataset_id,
            c.similarity_threshold,
            c.probing_adjacency_threshold,
            c.critical_escalation_threshold,
            c.lookback_window,
            c.lookback_seconds,
            c.cross_user_enabled,
            c.cross_user_severity,
        )

    if args.dry_run:
        logger.info("dry-run: not writing to the DB")
        return 0

    try:
        if args.replace:
            logger.warning(
                "--replace: wiping existing dataset_attack_configs before apply"
            )
            detector_config.reset_for_testing()
        for c in configs:
            detector_config.upsert_config(c)
    except Exception as exc:
        logger.exception("failed to apply attack configs: %s", exc)
        return 3

    logger.info("applied %d attack config rows", len(configs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
