"""monthly spend rollup (spend_months) for fast per-step budget checks

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-04 09:35:00.000000
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Expand only: a new table the previous release never reads. Backfill the current month per organization.
    op.create_table(
        "spend_months",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("month", sa.String(length=7), nullable=False),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organizations.id"), server_default="1", nullable=False),
        sa.Column("cost_micros", sa.BigInteger(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("user_id", "month"),
    )
    with op.batch_alter_table("spend_months", schema=None) as batch_op:
        batch_op.create_index("ix_spend_months_org_month", ["org_id", "month"], unique=False)

    conn = op.get_bind()
    orgs = conn.execute(sa.text("SELECT id, timezone FROM organizations")).fetchall()
    now = datetime.now(UTC)
    for org_id, tz_name in orgs:
        try:
            tz = ZoneInfo(tz_name) if tz_name else UTC
        except Exception:  # noqa: BLE001
            tz = UTC
        local = now.astimezone(tz)
        month_key = f"{local.year:04d}-{local.month:02d}"
        start = datetime(local.year, local.month, 1, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        end = (
            datetime(local.year + local.month // 12, local.month % 12 + 1, 1, tzinfo=tz)
            .astimezone(UTC)
            .replace(tzinfo=None)
        )
        rows = conn.execute(
            sa.text(
                "SELECT user_id, COALESCE(SUM(cost_micros), 0) "
                "FROM usage_events "
                "WHERE org_id = :org_id AND billed = :billed AND at >= :start AND at < :end "
                "GROUP BY user_id"
            ),
            {"org_id": org_id, "billed": True, "start": start, "end": end},
        ).fetchall()
        for user_id, cost in rows:
            conn.execute(
                sa.text(
                    "INSERT INTO spend_months (user_id, month, org_id, cost_micros) "
                    "VALUES (:user_id, :month, :org_id, :cost)"
                ),
                {"user_id": user_id, "month": month_key, "org_id": org_id, "cost": int(cost)},
            )


def downgrade() -> None:
    with op.batch_alter_table("spend_months", schema=None) as batch_op:
        batch_op.drop_index("ix_spend_months_org_month")
    op.drop_table("spend_months")
