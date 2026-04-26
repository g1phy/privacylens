"""Initial schema: users, epsilon_ledger, epsilon_transactions, audit_log

Revision ID: 0001
Revises:
Create Date: 2026-01-01 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── users ──────────────────────────────────────────────────────────────
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column(
            "role", sa.Text(), nullable=False, server_default=sa.text("'ANALYST'")
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("username", name="uq_users_username"),
    )

    # ── epsilon_ledger ─────────────────────────────────────────────────────
    op.create_table(
        "epsilon_ledger",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("dataset_id", sa.Text(), nullable=False),
        sa.Column("total_budget", sa.Numeric(10, 6), nullable=False),
        sa.Column(
            "consumed",
            sa.Numeric(10, 6),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "reserved",
            sa.Numeric(10, 6),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "composition_method",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'sequential'"),
        ),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "user_id",
            "dataset_id",
            name="uq_epsilon_ledger_tenant_user_dataset",
        ),
    )

    # ── epsilon_transactions ───────────────────────────────────────────────
    op.create_table(
        "epsilon_transactions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "ledger_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("epsilon_ledger.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("query_id", sa.Text(), nullable=False),
        sa.Column("requested_epsilon", sa.Numeric(10, 6), nullable=False),
        sa.Column("effective_epsilon", sa.Numeric(10, 6), nullable=False),
        sa.Column("epsilon_spent", sa.Numeric(10, 6), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "from_cache",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("completed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('RESERVED','COMMITTED','ROLLED_BACK')",
            name="ck_epsilon_transactions_status",
        ),
    )

    # ── audit_log ─────────────────────────────────────────────────────────
    op.create_table(
        "audit_log",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column(
            "timestamp",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("query_id", sa.Text(), nullable=False),
        sa.Column("dataset_id", sa.Text(), nullable=False),
        sa.Column("epsilon_spent", sa.Numeric(10, 6), nullable=False),
        sa.Column("query_fingerprint", sa.Text(), nullable=False),
        sa.Column(
            "attack_flags",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("sql_text", sa.Text(), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.UniqueConstraint("event_id", name="uq_audit_log_event_id"),
    )

    # ── indexes ────────────────────────────────────────────────────────────
    op.create_index(
        "ix_epsilon_transactions_ledger_id",
        "epsilon_transactions",
        ["ledger_id"],
    )
    op.create_index(
        "ix_audit_log_user_dataset",
        "audit_log",
        ["tenant_id", "user_id", "dataset_id"],
    )
    op.create_index(
        "ix_audit_log_timestamp",
        "audit_log",
        ["timestamp"],
    )


def downgrade() -> None:
    op.drop_index("ix_audit_log_timestamp", "audit_log")
    op.drop_index("ix_audit_log_user_dataset", "audit_log")
    op.drop_index("ix_epsilon_transactions_ledger_id", "epsilon_transactions")
    op.drop_table("audit_log")
    op.drop_table("epsilon_transactions")
    op.drop_table("epsilon_ledger")
    op.drop_table("users")
