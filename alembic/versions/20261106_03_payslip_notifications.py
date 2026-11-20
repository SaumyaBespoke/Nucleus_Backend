"""Add private payroll notification records.

Payroll uses nc_payroll_notification. This revision does not create,
alter, or drop the Leave Management notification table.

Revision ID: 20261106_03
Revises: 20261106_02
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_03"
down_revision: Union[str, Sequence[str], None] = "20261106_02"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("nc_payroll_notification"):
        return

    op.create_table(
        "nc_payroll_notification",
        sa.Column("notification_code", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("notification_type", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.String(length=500), nullable=False),
        sa.Column("resource_code", sa.UUID(), nullable=False),
        sa.Column(
            "delivery_status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["nc_user.user_id"]),
        sa.ForeignKeyConstraint(["created_by"], ["nc_user.user_id"]),
        sa.PrimaryKeyConstraint("notification_code"),
        sa.UniqueConstraint(
            "user_id",
            "notification_type",
            "resource_code",
            name="uq_payroll_notification_user_type_resource",
        ),
    )
    op.create_index("ix_nc_payroll_notification_user_id", "nc_payroll_notification", ["user_id"], unique=False)
    op.create_index(
        "ix_nc_payroll_notification_resource_code",
        "nc_payroll_notification",
        ["resource_code"],
        unique=False,
    )
    op.create_index(
        "ix_nc_payroll_notification_created_at",
        "nc_payroll_notification",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table("nc_payroll_notification"):
        op.drop_table("nc_payroll_notification")
