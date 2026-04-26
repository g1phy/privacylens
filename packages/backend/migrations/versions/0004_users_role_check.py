"""Add CHECK constraint on users.role so only ADMIN/ANALYST/AUDITOR are
allowed (RBAC Phase 2.12).

Pre-existing rows are normalised to uppercase and defaulted to ANALYST
for anything unrecognised so the constraint can be added without a
manual data fix first. This is a no-op for fresh installs (the 0001
migration already seeds ``'ANALYST'`` as the server_default).

Revision ID: 0004
Revises: 0003
Create Date: 2026-04-23 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_CHECK_NAME = "ck_users_role"
_VALID_ROLES_SQL = "('ADMIN', 'ANALYST', 'AUDITOR')"


def upgrade() -> None:
    # Normalise any existing rows so the CHECK can be added safely.
    op.execute(
        "UPDATE users SET role = UPPER(role) "
        "WHERE role IS NOT NULL AND role <> UPPER(role)"
    )
    op.execute(
        f"UPDATE users SET role = 'ANALYST' "
        f"WHERE role IS NULL OR role NOT IN {_VALID_ROLES_SQL}"
    )
    op.create_check_constraint(
        _CHECK_NAME,
        "users",
        f"role IN {_VALID_ROLES_SQL}",
    )


def downgrade() -> None:
    op.drop_constraint(_CHECK_NAME, "users", type_="check")
