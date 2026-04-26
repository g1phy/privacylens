"""Add query_results table for durable QueryResultEnvelope storage.

Revision ID: 0002
Revises: 0001
Create Date: 2026-04-22 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "query_results",
        sa.Column("query_id", sa.Text(), primary_key=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("dataset_id", sa.Text(), nullable=False),
        sa.Column("envelope", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_query_results_user",
        "query_results",
        ["tenant_id", "user_id"],
    )
    op.create_index(
        "ix_query_results_created_at",
        "query_results",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_query_results_created_at", "query_results")
    op.drop_index("ix_query_results_user", "query_results")
    op.drop_table("query_results")
