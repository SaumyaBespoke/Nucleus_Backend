"""Reject year-zero payroll periods at the database boundary.

Revision ID: 20261117_13
Revises: 20261111_12
"""

from alembic import op
import sqlalchemy as sa


revision = "20261117_13"
down_revision = "20261111_12"
branch_labels = None
depends_on = None


CONSTRAINT_NAME = "ck_payroll_run_pay_period_nonzero_year"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payroll_run")}
    if CONSTRAINT_NAME not in constraints:
        op.create_check_constraint(
            CONSTRAINT_NAME,
            "nc_payroll_run",
            "left(pay_period, 4) <> '0000'",
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payroll_run")}
    if CONSTRAINT_NAME in constraints:
        op.drop_constraint(CONSTRAINT_NAME, "nc_payroll_run", type_="check")
