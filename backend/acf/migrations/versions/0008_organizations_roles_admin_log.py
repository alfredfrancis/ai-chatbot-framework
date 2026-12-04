"""organizations, roles, deactivation and the admin log

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-03 10:21:54.024901
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

import acf.db  # noqa: F401 - autogenerate writes custom column types as acf.db.<Type>

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    organizations = op.create_table(
        "organizations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("timezone", sa.String(length=64), server_default="UTC", nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    # One company per install: its one row.
    now = datetime.now(UTC).replace(tzinfo=None)
    op.bulk_insert(organizations, [{"id": 1, "name": "", "timezone": "UTC", "settings": {}, "created_at": now}])
    op.create_table(
        "admin_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("org_id", sa.Integer(), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("target_user_id", sa.Integer(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"]),
        sa.ForeignKeyConstraint(["target_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("admin_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_admin_events_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_admin_events_target_user_id"), ["target_user_id"], unique=False)

    # Expand only: every new column is nullable or has a server default, so the previous release keeps working.
    # Never batch mode on users: on SQLite it copies the table and drops the old one, and with foreign keys on
    # that drop deletes every row that references a user (chats, tasks, ...).
    if op.get_bind().dialect.name == "sqlite":
        # SQLite adds a REFERENCES column only with a NULL default, and only in the ADD COLUMN itself.
        op.execute("ALTER TABLE users ADD COLUMN org_id INTEGER REFERENCES organizations (id)")
    else:
        op.add_column("users", sa.Column("org_id", sa.Integer(), nullable=True))
        op.create_foreign_key("fk_users_org_id", "users", "organizations", ["org_id"], ["id"])
    op.execute("UPDATE users SET org_id = 1")
    op.add_column("users", sa.Column("role", sa.String(length=16), server_default="member", nullable=False))
    op.add_column("users", sa.Column("disabled_at", sa.DateTime(), nullable=True))
    op.add_column("users", sa.Column("must_change_password", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("users", sa.Column("last_seen_at", sa.DateTime(), nullable=True))
    # The first owner is chosen at startup (acf.auth.ensure_admin): ACF_ADMIN_EMAIL's account, else the oldest.


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint("fk_users_org_id", "users", type_="foreignkey")
    for column in ("last_seen_at", "must_change_password", "disabled_at", "role", "org_id"):
        op.drop_column("users", column)
    with op.batch_alter_table("admin_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_admin_events_target_user_id"))
        batch_op.drop_index(batch_op.f("ix_admin_events_at"))
    op.drop_table("admin_events")
    op.drop_table("organizations")
