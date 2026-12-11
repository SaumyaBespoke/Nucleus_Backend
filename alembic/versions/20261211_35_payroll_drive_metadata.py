"""Record verified Google Drive checksums for external payroll registrations."""

import sqlalchemy as sa
from alembic import op

revision = "20261211_35"
down_revision = "20261211_34"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("nc_payslip", sa.Column("payslip_drive_sha256", sa.String(64)))
    op.create_index(
        "uq_nc_payslip_registered_drive_file", "nc_payslip", ["payslip_drive_file_id"],
        unique=True, postgresql_where=sa.text("payslip_drive_sha256 IS NOT NULL"),
    )


def downgrade() -> None:
    registered = op.get_bind().execute(sa.text(
        "SELECT 1 FROM nc_payslip WHERE payslip_drive_sha256 IS NOT NULL LIMIT 1"
    )).first()
    if registered is not None:
        raise RuntimeError("Cannot remove the verified Drive checksums of registered payslips")
    op.drop_index("uq_nc_payslip_registered_drive_file", table_name="nc_payslip")
    op.drop_column("nc_payslip", "payslip_drive_sha256")
