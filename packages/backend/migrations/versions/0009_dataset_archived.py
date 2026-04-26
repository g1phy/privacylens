"""Phase A dataset onboarding — soft-delete column for datasets.

Adds one nullable column:

  * ``datasets.archived_at`` — when set, the dataset is hidden from
    ``GET /v1/datasets`` and ``GET /v1/datasets/{id}/schema`` returns
    404. The row itself is preserved so historical audit entries that
    reference the dataset still resolve. Re-registering the dataset
    via the CLI clears ``archived_at`` (un-archive on overwrite).

There is no separate "datasets_archive" table or hard delete from the
CLI — soft-delete is sufficient for Phase A's "stop showing this in
the picker" use case, and preserving the row keeps the audit trail
self-contained.

Revision ID: 0009
Revises: 0008
Create Date: 2026-04-25 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "datasets",
        sa.Column(
            "archived_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("datasets", "archived_at")
