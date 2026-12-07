"""Add private S3 payslip locators and isolate legacy assistant history."""

from alembic import op
import sqlalchemy as sa

revision = "20261207_29"
down_revision = "20261207_28"
branch_labels = None
depends_on = None

_LEGACY_LOCATOR = "(payslip_storage_provider IS NULL AND (payslip_drive_file_id IS NULL OR payslip_drive_file_id = '') ) OR (payslip_storage_provider = 'local' AND payslip_file_path IS NOT NULL AND payslip_file_path <> '' AND payslip_file_path NOT LIKE 'gdrive:%' AND (payslip_drive_file_id IS NULL OR payslip_drive_file_id = '') ) OR (payslip_storage_provider = 'google_drive' AND payslip_drive_file_id IS NOT NULL AND payslip_drive_file_id <> '' AND (payslip_file_path IS NULL OR payslip_file_path = '') )"

def _replace_checks(*, allow_s3: bool) -> None:
    op.drop_constraint("ck_payslip_storage_locator", "nc_payslip", type_="check")
    op.drop_constraint("ck_payslip_storage_provider", "nc_payslip", type_="check")
    providers = "'local', 'google_drive', 's3'" if allow_s3 else "'local', 'google_drive'"
    op.create_check_constraint(
        "ck_payslip_storage_provider",
        "nc_payslip",
        f"payslip_storage_provider IS NULL OR payslip_storage_provider IN ({providers})",
    )
    locator = _LEGACY_LOCATOR
    if allow_s3:
        locator = (
            "(payslip_storage_provider IS NOT DISTINCT FROM 's3' "
            "AND payslip_s3_object_key IS NOT NULL AND btrim(payslip_s3_object_key) <> '' "
            "AND payslip_file_path IS NULL AND payslip_drive_file_id IS NULL) OR "
            "(payslip_storage_provider IS DISTINCT FROM 's3' "
            f"AND payslip_s3_object_key IS NULL AND ({locator}))"
        )
    op.create_check_constraint("ck_payslip_storage_locator", "nc_payslip", locator)


def upgrade() -> None:
    op.add_column("nc_payslip", sa.Column("payslip_s3_object_key", sa.String(1024)))
    _replace_checks(allow_s3=True)
    op.add_column(
        "nc_ai_message",
        sa.Column("delivery_era", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    # The legacy provider check rejects downgrade while any S3 records exist.
    _replace_checks(allow_s3=False)
    op.drop_column("nc_payslip", "payslip_s3_object_key")
    op.drop_column("nc_ai_message", "delivery_era")
