"""home state and home items tables

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-07 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "home_state",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="idle", nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("checked_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.String(length=300), server_default="", nullable=False),
        sa.Column("apps_json", sa.Text(), server_default="[]", nullable=False),
        sa.Column("timezone", sa.String(length=64), server_default="UTC", nullable=False),
        sa.Column("dismissed_json", sa.Text(), server_default="[]", nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
    )

    op.create_table(
        "home_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("thread", sa.String(length=200), server_default="", nullable=False),
        sa.Column("server", sa.String(length=40), server_default="", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("sort_at", sa.DateTime(), nullable=False),
        sa.Column("chat_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "kind", "key", name="uq_home_items_user_kind_key"),
    )
    with op.batch_alter_table("home_items", schema=None) as batch_op:
        batch_op.create_index("ix_home_items_user_id", ["user_id"], unique=False)
        batch_op.create_index("ix_home_items_user_kind_status", ["user_id", "kind", "status"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("home_items", schema=None) as batch_op:
        batch_op.drop_index("ix_home_items_user_kind_status")
        batch_op.drop_index("ix_home_items_user_id")
    op.drop_table("home_items")
    op.drop_table("home_state")
