"""Phase 3g — attack detection v2 per-dataset config.

Adds one table:

  * ``dataset_attack_configs`` — per-dataset tunables for the attack
    detector. One row per ``dataset_id``. Absence of a row means the
    detector uses code-level defaults (see
    :mod:`app.core.attack.detector_config`).

Columns:

  * ``similarity_threshold`` — min normalized similarity (0..1) before
    two queries are treated as a cluster. Higher → fewer averaging /
    probing flags.
  * ``probing_adjacency_threshold`` — min clustered neighbour count
    inside the lookback window before the cluster escalates from
    ``averaging`` to ``probing`` (a repeated "slice-and-compare"
    pattern).
  * ``critical_escalation_threshold`` — cluster size at which severity
    escalates to ``critical``.
  * ``lookback_window`` — number of most recent queries to consider.
  * ``lookback_seconds`` — max age (seconds) of a query kept in the
    window.
  * ``cross_user_enabled`` — turn cross-user correlation on/off.
  * ``cross_user_severity`` — which severity to raise when another
    user probes the same dataset with highly-similar predicates
    ('info', 'warning', 'critical').

CHECK constraints clamp the thresholds to valid ranges so a manual
SQL insert can't produce an always-trigger row.

Revision ID: 0007
Revises: 0006
Create Date: 2026-04-23 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "dataset_attack_configs",
        sa.Column("dataset_id", sa.Text(), primary_key=True),
        sa.Column(
            "similarity_threshold",
            sa.Numeric(4, 3),
            nullable=False,
            server_default=sa.text("0.75"),
        ),
        sa.Column(
            "probing_adjacency_threshold",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("3"),
        ),
        sa.Column(
            "critical_escalation_threshold",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("6"),
        ),
        sa.Column(
            "lookback_window",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("20"),
        ),
        sa.Column(
            "lookback_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("3600"),
        ),
        sa.Column(
            "cross_user_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "cross_user_severity",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'warning'"),
        ),
        sa.Column(
            "created_at",
            sa.dialects.postgresql.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.dialects.postgresql.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.dataset_id"],
            name="fk_dataset_attack_configs_dataset",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "similarity_threshold >= 0 AND similarity_threshold <= 1",
            name="ck_dataset_attack_configs_similarity_range",
        ),
        sa.CheckConstraint(
            "probing_adjacency_threshold >= 1",
            name="ck_dataset_attack_configs_probing_min",
        ),
        sa.CheckConstraint(
            "critical_escalation_threshold >= probing_adjacency_threshold",
            name="ck_dataset_attack_configs_critical_ordering",
        ),
        sa.CheckConstraint(
            "lookback_window >= 1",
            name="ck_dataset_attack_configs_lookback_window_min",
        ),
        sa.CheckConstraint(
            "lookback_seconds >= 1",
            name="ck_dataset_attack_configs_lookback_seconds_min",
        ),
        sa.CheckConstraint(
            "cross_user_severity IN ('info','warning','critical')",
            name="ck_dataset_attack_configs_cross_user_severity",
        ),
    )


def downgrade() -> None:
    op.drop_table("dataset_attack_configs")
