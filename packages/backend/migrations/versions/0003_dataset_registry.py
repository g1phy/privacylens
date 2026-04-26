"""Add datasets + dataset_columns tables for the DB-backed registry.

Revision ID: 0003
Revises: 0002
Create Date: 2026-04-23 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "datasets",
        sa.Column("dataset_id", sa.Text(), primary_key=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("parquet_path", sa.Text(), nullable=False),
        sa.Column("table_name", sa.Text(), nullable=False, unique=True),
        sa.Column("row_count_approx", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "epsilon_budget_total",
            sa.Numeric(10, 6),
            nullable=False,
            server_default="10.0",
        ),
        sa.Column("min_group_size", sa.Integer(), nullable=False, server_default="5"),
        sa.Column(
            "allowed_aggregations",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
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
    op.create_table(
        "dataset_columns",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "dataset_id",
            sa.Text(),
            sa.ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("configured_min", sa.Numeric(20, 6), nullable=True),
        sa.Column("configured_max", sa.Numeric(20, 6), nullable=True),
        sa.Column("default_sensitivity", sa.Numeric(20, 6), nullable=True),
        sa.Column(
            "forbidden", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("categories", postgresql.JSONB(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint(
            "dataset_id", "name", name="uq_dataset_columns_dataset_name"
        ),
        sa.CheckConstraint(
            "type IN ('numeric','integer','categorical','text')",
            name="ck_dataset_columns_type",
        ),
    )
    op.create_index(
        "ix_dataset_columns_dataset_id", "dataset_columns", ["dataset_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_dataset_columns_dataset_id", "dataset_columns")
    op.drop_table("dataset_columns")
    op.drop_table("datasets")
