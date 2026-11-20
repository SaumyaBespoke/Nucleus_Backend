"""Add payslip document storage provider and Drive file id columns.

Revision ID: 20261121_22
Revises: 20261120_21

Existing local ``payslip_file_path`` values are preserved. Transitional
``gdrive:<file_id>`` locators are moved into dedicated columns so paths and
Drive ids are never ambiguous.

Downgrade restores Drive locators to ``payslip_file_path`` as ``gdrive:<id>``
before dropping the dedicated columns so identifiers are not discarded.
Limitations after Drive has been used in production:
- Downgrade cannot recreate Drive folder structure or file contents; it only
  restores the locator string needed by pre-migration runtime code.
- Rows with an empty or inconsistent Drive id cannot be restored to a usable
  locator and are left without a path (same missing-document state as before).
- Apply upgrade and the matching ORM mapping together; do not run one without
  the other.

This migration is not applied automatically.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261121_22"
down_revision = "20261120_21"
branch_labels = None
depends_on = None

# Keep in sync with services.payroll.payslip_documents / storage.types.
_PROVIDER_CHECK = (
    "payslip_storage_provider IS NULL OR "
    "payslip_storage_provider IN ('local', 'google_drive')"
)
_LOCATOR_CHECK = (
    "("
    "payslip_storage_provider IS NULL "
    "AND (payslip_drive_file_id IS NULL OR payslip_drive_file_id = '') "
    ") OR ("
    "payslip_storage_provider = 'local' "
    "AND payslip_file_path IS NOT NULL "
    "AND payslip_file_path <> '' "
    "AND payslip_file_path NOT LIKE 'gdrive:%' "
    "AND (payslip_drive_file_id IS NULL OR payslip_drive_file_id = '') "
    ") OR ("
    "payslip_storage_provider = 'google_drive' "
    "AND payslip_drive_file_id IS NOT NULL "
    "AND payslip_drive_file_id <> '' "
    "AND (payslip_file_path IS NULL OR payslip_file_path = '') "
    ")"
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_payslip"):
        return
    columns = {column["name"] for column in inspector.get_columns("nc_payslip")}
    if "payslip_storage_provider" not in columns:
        op.add_column(
            "nc_payslip",
            sa.Column("payslip_storage_provider", sa.String(length=20), nullable=True),
        )
    if "payslip_drive_file_id" not in columns:
        op.add_column(
            "nc_payslip",
            sa.Column("payslip_drive_file_id", sa.String(length=128), nullable=True),
        )

    # Clear malformed empty transitional locators before backfill.
    op.execute(
        sa.text(
            "UPDATE nc_payslip "
            "SET payslip_file_path = NULL "
            "WHERE payslip_file_path = 'gdrive:'"
        )
    )

    # Backfill local paths (preserve path values).
    op.execute(
        sa.text(
            "UPDATE nc_payslip "
            "SET payslip_storage_provider = 'local', "
            "    payslip_drive_file_id = NULL "
            "WHERE payslip_file_path IS NOT NULL "
            "AND payslip_file_path <> '' "
            "AND payslip_file_path NOT LIKE 'gdrive:%' "
            "AND (payslip_storage_provider IS NULL OR payslip_storage_provider = 'local')"
        )
    )
    # Move unambiguous gdrive: locators into dedicated columns.
    op.execute(
        sa.text(
            "UPDATE nc_payslip "
            "SET payslip_storage_provider = 'google_drive', "
            "    payslip_drive_file_id = substr(payslip_file_path, 8), "
            "    payslip_file_path = NULL "
            "WHERE payslip_file_path LIKE 'gdrive:%' "
            "AND length(payslip_file_path) > 7 "
            "AND (payslip_storage_provider IS NULL OR payslip_storage_provider = 'google_drive')"
        )
    )

    existing = {
        constraint["name"]
        for constraint in inspector.get_check_constraints("nc_payslip")
    }
    if "ck_payslip_storage_locator" in existing:
        op.drop_constraint("ck_payslip_storage_locator", "nc_payslip", type_="check")
    if "ck_payslip_storage_provider" in existing:
        op.drop_constraint("ck_payslip_storage_provider", "nc_payslip", type_="check")
    op.create_check_constraint(
        "ck_payslip_storage_provider",
        "nc_payslip",
        _PROVIDER_CHECK,
    )
    op.create_check_constraint(
        "ck_payslip_storage_locator",
        "nc_payslip",
        _LOCATOR_CHECK,
    )


def downgrade() -> None:
    """Restore Drive locators to payslip_file_path before dropping columns.

    Local paths are left unchanged. Drive rows become ``gdrive:<file_id>``.
    Empty or missing Drive ids cannot be restored and remain without a path.
    """
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_payslip"):
        return
    columns = {column["name"] for column in inspector.get_columns("nc_payslip")}
    has_provider = "payslip_storage_provider" in columns
    has_drive_id = "payslip_drive_file_id" in columns

    existing = {
        constraint["name"]
        for constraint in inspector.get_check_constraints("nc_payslip")
    }
    if "ck_payslip_storage_locator" in existing:
        op.drop_constraint("ck_payslip_storage_locator", "nc_payslip", type_="check")
    if "ck_payslip_storage_provider" in existing:
        op.drop_constraint("ck_payslip_storage_provider", "nc_payslip", type_="check")

    if has_drive_id:
        # Prefer explicit google_drive provider rows.
        if has_provider:
            op.execute(
                sa.text(
                    "UPDATE nc_payslip "
                    "SET payslip_file_path = 'gdrive:' || payslip_drive_file_id "
                    "WHERE payslip_storage_provider = 'google_drive' "
                    "AND payslip_drive_file_id IS NOT NULL "
                    "AND payslip_drive_file_id <> '' "
                    "AND (payslip_file_path IS NULL OR payslip_file_path = '')"
                )
            )
        # Preserve any Drive id that would otherwise be discarded.
        op.execute(
            sa.text(
                "UPDATE nc_payslip "
                "SET payslip_file_path = 'gdrive:' || payslip_drive_file_id "
                "WHERE payslip_drive_file_id IS NOT NULL "
                "AND payslip_drive_file_id <> '' "
                "AND (payslip_file_path IS NULL OR payslip_file_path = '')"
            )
        )
        op.drop_column("nc_payslip", "payslip_drive_file_id")
    if has_provider:
        op.drop_column("nc_payslip", "payslip_storage_provider")
