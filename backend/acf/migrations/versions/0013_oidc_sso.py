"""OIDC single sign-on: provider settings on organizations, oidc_sub on users, and oidc_logins state table

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-04 09:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import acf.db  # noqa: F401 - autogenerate writes custom column types as acf.db.<Type>

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Expand only: nullable columns on existing tables and a new state table.
    with op.batch_alter_table("organizations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("oidc_issuer", sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column("oidc_client_id", sa.String(length=300), nullable=True))
        batch_op.add_column(sa.Column("oidc_client_secret", acf.db.EncryptedText(), nullable=True))
        batch_op.add_column(sa.Column("oidc_name", sa.String(length=100), nullable=True))

    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(sa.Column("oidc_sub", sa.String(length=300), nullable=True))
        batch_op.create_index("ix_users_oidc_sub", ["oidc_sub"], unique=False)

    op.create_table(
        "oidc_logins",
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("nonce", sa.String(length=128), nullable=False),
        sa.Column("code_verifier", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("state_hash"),
    )


def downgrade() -> None:
    op.drop_table("oidc_logins")
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_index("ix_users_oidc_sub")
        batch_op.drop_column("oidc_sub")
    with op.batch_alter_table("organizations", schema=None) as batch_op:
        batch_op.drop_column("oidc_name")
        batch_op.drop_column("oidc_client_secret")
        batch_op.drop_column("oidc_client_id")
        batch_op.drop_column("oidc_issuer")
