"""Restore legacy payslip columns removed by an earlier local migration.

Revision ID: 20261118_18
Revises: 20261118_17
"""

from alembic import op
import sqlalchemy as sa


revision = "20261118_18"
down_revision = "20261118_17"
branch_labels = None
depends_on = None


LEGACY_COLUMNS = (
    ("payslip_status", sa.Column("payslip_status", sa.Integer(), nullable=True)),
    ("payslip_month", sa.Column("payslip_month", sa.String(length=10), nullable=True)),
    ("payslip_year", sa.Column("payslip_year", sa.String(length=10), nullable=True)),
    ("payslip_id", sa.Column("payslip_id", sa.Integer(), nullable=True)),
)


def upgrade() -> None:
    """Keep legacy columns during the transition to the payroll lifecycle."""
    inspector = sa.inspect(op.get_bind())
    existing_columns = {item["name"]: item for item in inspector.get_columns("nc_payslip")}
    for name, column in LEGACY_COLUMNS:
        if name not in existing_columns:
            op.add_column("nc_payslip", column)
    inspector.clear_cache()
    payslip_id = {item["name"]: item for item in inspector.get_columns("nc_payslip")}.get("payslip_id")
    # The initial schema created payslip_id as NOT NULL. The payroll model does
    # not write it, and this revision's restored column is nullable. Keep every
    # stored value and the existing unique index; do not move payslip_code_seq.
    if payslip_id is not None and payslip_id["nullable"] is False:
        op.alter_column(
            "nc_payslip",
            "payslip_id",
            existing_type=sa.Integer(),
            nullable=True,
        )


def downgrade() -> None:
    """Do not drop compatibility columns during a rollback."""
    pass
