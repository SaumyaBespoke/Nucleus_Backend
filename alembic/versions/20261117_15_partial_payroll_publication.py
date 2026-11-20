"""Allow a payroll month to publish reviewed payslips in stages.

Revision ID: 20261117_15
Revises: 20261117_14
"""

from alembic import op
import sqlalchemy as sa


revision = "20261117_15"
down_revision = "20261117_14"
branch_labels = None
depends_on = None


CONSTRAINT_NAME = "ck_payroll_run_lifecycle_status"
NEW_RULE = "lifecycle_status IN ('preparing', 'under_review', 'partially_published', 'published')"
OLD_RULE = "lifecycle_status IN ('preparing', 'under_review', 'published')"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payroll_run")}
    if CONSTRAINT_NAME in constraints:
        op.drop_constraint(CONSTRAINT_NAME, "nc_payroll_run", type_="check")
    op.create_check_constraint(CONSTRAINT_NAME, "nc_payroll_run", NEW_RULE)


def downgrade() -> None:
    # A downgrade cannot faithfully express a partially published month in the
    # old model. Keep it open rather than claiming it was fully published.
    op.execute("UPDATE nc_payroll_run SET lifecycle_status = 'preparing' WHERE lifecycle_status = 'partially_published'")
    inspector = sa.inspect(op.get_bind())
    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payroll_run")}
    if CONSTRAINT_NAME in constraints:
        op.drop_constraint(CONSTRAINT_NAME, "nc_payroll_run", type_="check")
    op.create_check_constraint(CONSTRAINT_NAME, "nc_payroll_run", OLD_RULE)
