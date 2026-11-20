"""Add the monthly payroll-run container and link it to payslips.

Revision ID: 20261106_02
Revises: 20261106_01
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_02"
down_revision: Union[str, Sequence[str], None] = "20261106_01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("nc_payroll_run"):
        op.create_table(
            "nc_payroll_run",
            sa.Column("payroll_run_code", sa.UUID(), nullable=False),
            sa.Column("pay_period", sa.String(length=7), nullable=False),
            sa.Column(
                "lifecycle_status",
                sa.String(length=20),
                nullable=False,
                server_default=sa.text("'preparing'"),
            ),
            sa.Column("created_by", sa.UUID(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_by", sa.UUID(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("published_by", sa.UUID(), nullable=True),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "pay_period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
                name="ck_payroll_run_pay_period_format",
            ),
            sa.CheckConstraint(
                "lifecycle_status IN ('preparing', 'under_review', 'published')",
                name="ck_payroll_run_lifecycle_status",
            ),
            sa.ForeignKeyConstraint(["created_by"], ["nc_user.user_id"]),
            sa.ForeignKeyConstraint(["updated_by"], ["nc_user.user_id"]),
            sa.ForeignKeyConstraint(["published_by"], ["nc_user.user_id"]),
            sa.PrimaryKeyConstraint("payroll_run_code"),
            sa.UniqueConstraint("pay_period", name="uq_payroll_run_pay_period"),
        )
        op.create_index("ix_nc_payroll_run_pay_period", "nc_payroll_run", ["pay_period"], unique=False)

    inspector.clear_cache()
    payslip_columns = {column["name"] for column in inspector.get_columns("nc_payslip")}
    if "payroll_run_code" not in payslip_columns:
        op.add_column("nc_payslip", sa.Column("payroll_run_code", sa.UUID(), nullable=True))
        inspector.clear_cache()

    payslip_foreign_keys = inspector.get_foreign_keys("nc_payslip")
    foreign_key_columns = {tuple(key["constrained_columns"]) for key in payslip_foreign_keys}
    if ("payroll_run_code",) not in foreign_key_columns:
        op.create_foreign_key(
            "fk_payslip_payroll_run",
            "nc_payslip",
            "nc_payroll_run",
            ["payroll_run_code"],
            ["payroll_run_code"],
        )

    inspector.clear_cache()
    payslip_indexes = {index["name"] for index in inspector.get_indexes("nc_payslip")}
    if "ix_nc_payslip_payroll_run_code" not in payslip_indexes:
        op.create_index("ix_nc_payslip_payroll_run_code", "nc_payslip", ["payroll_run_code"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("nc_payslip"):
        indexes = {index["name"] for index in inspector.get_indexes("nc_payslip")}
        if "ix_nc_payslip_payroll_run_code" in indexes:
            op.drop_index("ix_nc_payslip_payroll_run_code", table_name="nc_payslip")

        for foreign_key in inspector.get_foreign_keys("nc_payslip"):
            if foreign_key["name"] == "fk_payslip_payroll_run":
                op.drop_constraint("fk_payslip_payroll_run", "nc_payslip", type_="foreignkey")

        columns = {column["name"] for column in inspector.get_columns("nc_payslip")}
        if "payroll_run_code" in columns:
            op.drop_column("nc_payslip", "payroll_run_code")

    if inspector.has_table("nc_payroll_run"):
        op.drop_table("nc_payroll_run")
