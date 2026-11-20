"""Track configurable email delivery for payroll notifications.

These columns belong to nc_payroll_notification. The Leave Management
notification table is not read or changed.

Revision ID: 20261106_08
Revises: 20261106_07
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_08"
down_revision: Union[str, Sequence[str], None] = "20261106_07"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("nc_payroll_notification")}
    if "email_delivery_status" not in columns:
        op.add_column(
            "nc_payroll_notification",
            sa.Column("email_delivery_status", sa.String(length=20), nullable=False, server_default=sa.text("'pending'")),
        )
    if "email_sent_at" not in columns:
        op.add_column("nc_payroll_notification", sa.Column("email_sent_at", sa.DateTime(timezone=True), nullable=True))
    if "email_last_error" not in columns:
        op.add_column("nc_payroll_notification", sa.Column("email_last_error", sa.String(length=500), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("nc_payroll_notification")}
    for column_name in ("email_last_error", "email_sent_at", "email_delivery_status"):
        if column_name in columns:
            op.drop_column("nc_payroll_notification", column_name)
