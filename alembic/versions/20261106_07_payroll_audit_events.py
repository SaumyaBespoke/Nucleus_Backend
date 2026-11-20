"""Add immutable payroll audit events.

Revision ID: 20261106_07
Revises: 20261106_06
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_07"
down_revision: Union[str, Sequence[str], None] = "20261106_06"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_payroll_audit_event"):
        _create_audit_table()
    inspector.clear_cache()
    indexes = {item["name"] for item in inspector.get_indexes("nc_payroll_audit_event")}
    for column_name in ("actor_user_id", "action", "payroll_run_code", "payslip_code", "employee_user_id", "created_at"):
        index_name = f"ix_nc_payroll_audit_event_{column_name}"
        if index_name not in indexes:
            op.create_index(index_name, "nc_payroll_audit_event", [column_name], unique=False)


def _create_audit_table() -> None:
    op.create_table(
        "nc_payroll_audit_event",
        sa.Column("audit_event_code", sa.UUID(), nullable=False),
        sa.Column("actor_user_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("payroll_run_code", sa.UUID(), nullable=True),
        sa.Column("payslip_code", sa.UUID(), nullable=True),
        sa.Column("employee_user_id", sa.UUID(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["nc_user.user_id"]),
        sa.ForeignKeyConstraint(["employee_user_id"], ["nc_user.user_id"]),
        sa.ForeignKeyConstraint(["payroll_run_code"], ["nc_payroll_run.payroll_run_code"]),
        sa.ForeignKeyConstraint(["payslip_code"], ["nc_payslip.payslip_code"]),
        sa.PrimaryKeyConstraint("audit_event_code"),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("nc_payroll_audit_event"):
        op.drop_table("nc_payroll_audit_event")
