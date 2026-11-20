"""Store employer PF separately from employee payroll deductions.

Revision ID: 20261111_11
Revises: 20261111_10
Create Date: 2026-11-11
"""

from alembic import op
import sqlalchemy as sa


revision = "20261111_11"
down_revision = "20261111_10"
branch_labels = None
depends_on = None


def _has_column(table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def upgrade() -> None:
    if not _has_column("nc_compensation_details", "employer_pf"):
        op.add_column("nc_compensation_details", sa.Column("employer_pf", sa.Numeric(14, 2), nullable=True))


def downgrade() -> None:
    if _has_column("nc_compensation_details", "employer_pf"):
        op.drop_column("nc_compensation_details", "employer_pf")
