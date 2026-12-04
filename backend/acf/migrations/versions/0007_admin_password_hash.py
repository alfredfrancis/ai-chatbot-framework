"""admin password hash

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-04 08:55:37.724229
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import acf.db  # noqa: F401 - autogenerate writes custom column types as acf.db.<Type>

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Empty for every existing account; ensure_admin fills it in for the main account at startup.
    op.add_column("users", sa.Column("admin_password_hash", sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_column("admin_password_hash")
