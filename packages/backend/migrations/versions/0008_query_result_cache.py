"""Phase 3i — saved queries / cached noisy answers.

Adds one table:

  * ``query_result_cache`` — durable store of noisy answers keyed by
    ``(tenant_id, user_id, dataset_id, fingerprint)`` with a bounded TTL.
    A cache hit returns the SAME noisy bytes that were previously produced
    (no resample) and skips the budget charge for the TTL window.

Why a dedicated table rather than extending ``query_results``:

  * ``query_results`` is keyed by ``query_id`` and acts as the durable
    audit record for every executed / pending envelope. The cache is keyed
    by a content fingerprint and may be evicted on TTL expiry — mixing the
    two would confuse audit semantics.
  * Lookups here are by ``(tenant, user, dataset, fingerprint)``; a unique
    constraint on that tuple enforces single-row-per-identity and gives
    PostgreSQL an index for the hot path.

The ``epsilon_spent`` column captures the ε that the FIRST execution
charged, kept purely for operator visibility ("how much did this cached
answer originally cost"). Charging on cache-hits is always zero and
does not read this column.

Revision ID: 0008
Revises: 0007
Create Date: 2026-04-23 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "query_result_cache",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("dataset_id", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("envelope", postgresql.JSONB(), nullable=False),
        sa.Column(
            "epsilon_spent",
            sa.Numeric(10, 6),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "cached_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "expires_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "user_id",
            "dataset_id",
            "fingerprint",
            name="uq_query_result_cache_identity",
        ),
    )
    op.create_index(
        "ix_query_result_cache_expires_at",
        "query_result_cache",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_query_result_cache_expires_at", "query_result_cache")
    op.drop_table("query_result_cache")
