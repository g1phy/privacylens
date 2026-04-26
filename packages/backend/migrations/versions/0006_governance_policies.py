"""Phase 3f — role-based privacy policies / governance.

Adds two tables that back the governance layer:

  * ``column_policies`` — per-role, per-column allow/deny + per-query
    ε cap. One row per ``(dataset_id, role, column_name)``.
  * ``role_daily_quotas`` — per-role, per-dataset daily ε cap. One row
    per ``(dataset_id, role)``.

Both tables are additive: absence of a row means "no governance-level
restriction" (allow for column_policies; no daily cap for
role_daily_quotas — the dataset's ε budget remains the ledger-enforced
ceiling). Governance rules are opt-in per (dataset, role[, column]).
The enforcement layer composes these with the existing
``dataset_columns.forbidden`` flag — deny wins at every level.

CHECK constraints pin ``role`` to the closed set ('ADMIN','ANALYST',
'AUDITOR') so typos in a manual SQL insert can't silently produce rows
that never match a request.

Revision ID: 0006
Revises: 0005
Create Date: 2026-04-23 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "column_policies",
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "dataset_id",
            sa.Text(),
            sa.ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("column_name", sa.Text(), nullable=False),
        sa.Column(
            "allow", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column("max_epsilon_per_query", sa.Numeric(10, 6), nullable=True),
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
        sa.UniqueConstraint(
            "dataset_id", "role", "column_name",
            name="uq_column_policies_dataset_role_column",
        ),
        sa.CheckConstraint(
            "role IN ('ADMIN','ANALYST','AUDITOR')",
            name="ck_column_policies_role",
        ),
    )
    op.create_index(
        "ix_column_policies_dataset_role",
        "column_policies",
        ["dataset_id", "role"],
    )

    op.create_table(
        "role_daily_quotas",
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "dataset_id",
            sa.Text(),
            sa.ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("daily_epsilon", sa.Numeric(10, 6), nullable=False),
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
        sa.UniqueConstraint(
            "dataset_id", "role",
            name="uq_role_daily_quotas_dataset_role",
        ),
        sa.CheckConstraint(
            "role IN ('ADMIN','ANALYST','AUDITOR')",
            name="ck_role_daily_quotas_role",
        ),
    )
    op.create_index(
        "ix_role_daily_quotas_dataset_role",
        "role_daily_quotas",
        ["dataset_id", "role"],
    )


def downgrade() -> None:
    op.drop_index("ix_role_daily_quotas_dataset_role", table_name="role_daily_quotas")
    op.drop_table("role_daily_quotas")
    op.drop_index("ix_column_policies_dataset_role", table_name="column_policies")
    op.drop_table("column_policies")
