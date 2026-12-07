"""Remove retired payroll data and normalize legacy Payroll Admin accounts."""

from alembic import op

revision = "20261207_30"
down_revision = "20261207_29"
branch_labels = None
depends_on = None

_PAYSLIP_LEGACY_COLUMNS = (
    "payroll_run_code",
    "compensation_code",
    "period_start",
    "period_end",
    "payment_date",
    "paid_days",
    "lop_days",
    "gross_earnings",
    "total_deductions",
    "net_pay",
    "employee_snapshot",
    "calculation_snapshot",
    "correction_reason",
    "reviewed_by",
    "reviewed_at",
    "rejection_reason",
    "rejected_by",
    "rejected_at",
)


def upgrade() -> None:
    op.drop_table("nc_annual_tax_computation")
    op.drop_table("nc_employee_tax_profile")
    op.drop_table("nc_tax_policy_version")
    op.drop_table("nc_payslip_line")
    op.drop_table("nc_payroll_notification")
    op.drop_table("nc_payroll_audit_event")

    for column in _PAYSLIP_LEGACY_COLUMNS:
        op.drop_column("nc_payslip", column)

    op.drop_table("nc_payroll_run")
    op.drop_table("nc_compensation_details")
    op.execute('UPDATE nc_user SET "accessLevel" = 1 WHERE "accessLevel" = 4')


def downgrade() -> None:
    raise RuntimeError("Retired payroll data and role assignments require restoring a pre-cleanup backup.")
