"""Use precise salary money types while retaining legacy payslip fields.

Revision ID: 20261118_16
Revises: 20261117_15
"""

from alembic import op
import sqlalchemy as sa


revision = "20261118_16"
down_revision = "20261117_15"
branch_labels = None
depends_on = None


MONEY_COLUMNS = ("basic_salary", "hra", "special_allowance")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    compensation_columns = {item["name"]: item for item in inspector.get_columns("nc_compensation_details")}
    for name in MONEY_COLUMNS:
        if name not in compensation_columns:
            op.add_column("nc_compensation_details", sa.Column(name, sa.Numeric(14, 2), nullable=True))
            continue
        if not isinstance(compensation_columns[name]["type"], sa.Numeric):
            op.alter_column(
                "nc_compensation_details",
                name,
                existing_type=sa.Integer(),
                type_=sa.Numeric(14, 2),
                postgresql_using=f"{name}::numeric(14, 2)",
            )


def downgrade() -> None:
    # Restoring the old integer types loses paise. Legacy payslip fields are
    # intentionally retained, so a rollback does not need to recreate them.
    inspector = sa.inspect(op.get_bind())
    compensation_columns = {item["name"]: item for item in inspector.get_columns("nc_compensation_details")}
    for name in MONEY_COLUMNS:
        if name in compensation_columns and not isinstance(compensation_columns[name]["type"], sa.Integer):
            op.alter_column(
                "nc_compensation_details",
                name,
                existing_type=sa.Numeric(14, 2),
                type_=sa.Integer(),
                postgresql_using=f"trunc({name})::integer",
            )
