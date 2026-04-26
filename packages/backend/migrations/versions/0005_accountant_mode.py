"""Add per-transaction accountant metadata for the Phase 3c RDP cutover.

Adds three columns to ``epsilon_transactions``:
  * ``accountant_mode``   — which accountant produced this row's charge
                            ('sequential' | 'shadow' | 'rdp').
  * ``mechanism_type``    — which DP mechanism was used ('laplace' today).
  * ``delta_spent``       — δ attributed to this query (0 under pure
                            Laplace; non-zero under Gaussian once Phase
                            3.2 lands).

Historical rows are backfilled:
  * ``accountant_mode = 'sequential'`` — every charge prior to this
    migration was produced by basic composition, so tagging them as
    sequential preserves the total under the legacy accountant.
  * ``mechanism_type = 'laplace'``     — the only mechanism wired in
    before Phase 3.2.
  * ``delta_spent = 0``                — pure Laplace is (ε, 0)-DP.

A CHECK constraint pins the valid set of ``accountant_mode`` values so
typos in a manual SQL update can't produce silently-unaccounted rows.

Revision ID: 0005
Revises: 0004
Create Date: 2026-04-23 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE = "epsilon_transactions"
_CHECK_NAME = "ck_epsilon_transactions_accountant_mode"
_VALID_MODES_SQL = "('sequential', 'shadow', 'rdp')"


def upgrade() -> None:
    # Add nullable first so the backfill can set values before we flip
    # NOT NULL — avoids a schema-lock-scan-in-one-go on large tables.
    op.add_column(
        _TABLE,
        sa.Column("accountant_mode", sa.Text(), nullable=True),
    )
    op.add_column(
        _TABLE,
        sa.Column("mechanism_type", sa.Text(), nullable=True),
    )
    op.add_column(
        _TABLE,
        sa.Column("delta_spent", sa.Numeric(12, 10), nullable=True),
    )

    op.execute(
        f"UPDATE {_TABLE} "
        f"SET accountant_mode = 'sequential' "
        f"WHERE accountant_mode IS NULL"
    )
    op.execute(
        f"UPDATE {_TABLE} "
        f"SET mechanism_type = 'laplace' "
        f"WHERE mechanism_type IS NULL"
    )
    op.execute(
        f"UPDATE {_TABLE} "
        f"SET delta_spent = 0 "
        f"WHERE delta_spent IS NULL"
    )

    op.alter_column(_TABLE, "accountant_mode", nullable=False)
    op.alter_column(_TABLE, "mechanism_type", nullable=False)
    op.alter_column(_TABLE, "delta_spent", nullable=False)

    op.create_check_constraint(
        _CHECK_NAME,
        _TABLE,
        f"accountant_mode IN {_VALID_MODES_SQL}",
    )


def downgrade() -> None:
    op.drop_constraint(_CHECK_NAME, _TABLE, type_="check")
    op.drop_column(_TABLE, "delta_spent")
    op.drop_column(_TABLE, "mechanism_type")
    op.drop_column(_TABLE, "accountant_mode")
