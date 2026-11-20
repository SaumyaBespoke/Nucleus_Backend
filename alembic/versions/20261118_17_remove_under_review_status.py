"""Remove the obsolete payroll-run under_review lifecycle state.

Revision ID: 20261118_17
Revises: 20261118_16
"""

from alembic import op
import sqlalchemy as sa


revision = "20261118_17"
down_revision = "20261118_16"
branch_labels = None
depends_on = None


CONSTRAINT_NAME = "ck_payroll_run_lifecycle_status"
CURRENT_RULE = "lifecycle_status IN ('preparing', 'partially_published', 'published')"
PREVIOUS_RULE = "lifecycle_status IN ('preparing', 'under_review', 'partially_published', 'published')"


def upgrade() -> None:
    # Existing under_review rows were not published as a batch.  Preserve any
    # published employee slips, but return the run to an editable state.
    op.execute(
        """
        UPDATE nc_payroll_run AS payroll_run
        SET lifecycle_status = CASE
            WHEN EXISTS (
                SELECT 1
                FROM nc_payslip
                WHERE nc_payslip.payroll_run_code = payroll_run.payroll_run_code
                  AND nc_payslip.lifecycle_status = 'published'
            ) THEN 'partially_published'
            ELSE 'preparing'
        END
        WHERE payroll_run.lifecycle_status = 'under_review'
        """
    )
    inspector = sa.inspect(op.get_bind())
    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payroll_run")}
    if CONSTRAINT_NAME in constraints:
        op.drop_constraint(CONSTRAINT_NAME, "nc_payroll_run", type_="check")
    op.create_check_constraint(CONSTRAINT_NAME, "nc_payroll_run", CURRENT_RULE)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payroll_run")}
    if CONSTRAINT_NAME in constraints:
        op.drop_constraint(CONSTRAINT_NAME, "nc_payroll_run", type_="check")
    op.create_check_constraint(CONSTRAINT_NAME, "nc_payroll_run", PREVIOUS_RULE)
