"""Track payroll registrations and pin their S3 document versions."""

import sqlalchemy as sa
from alembic import op

revision = "20261211_34"
down_revision = "20261210_33"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("nc_payslip", sa.Column("external_payslip_id", sa.String(100)))
    op.add_column("nc_payslip", sa.Column("payslip_s3_version_id", sa.String(1024)))
    op.create_unique_constraint("uq_nc_payslip_external_id", "nc_payslip", ["external_payslip_id"])


def downgrade() -> None:
    imported = op.get_bind().execute(sa.text(
        "SELECT 1 FROM nc_payslip WHERE external_payslip_id IS NOT NULL "
        "OR payslip_s3_version_id IS NOT NULL LIMIT 1"
    )).first()
    if imported is not None:
        raise RuntimeError("Cannot remove metadata for registered payroll payslips")
    op.drop_constraint("uq_nc_payslip_external_id", "nc_payslip", type_="unique")
    op.drop_column("nc_payslip", "payslip_s3_version_id")
    op.drop_column("nc_payslip", "external_payslip_id")
