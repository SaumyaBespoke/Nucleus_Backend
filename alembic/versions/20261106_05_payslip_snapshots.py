"""Store final monthly payslip snapshots and detailed payslip rows.

Revision ID: 20261106_05
Revises: 20261106_04
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_05"
down_revision: Union[str, Sequence[str], None] = "20261106_04"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("nc_payslip")}
    additions = (
        ("compensation_code", sa.Column("compensation_code", sa.UUID(), nullable=True)),
        ("period_start", sa.Column("period_start", sa.Date(), nullable=True)),
        ("period_end", sa.Column("period_end", sa.Date(), nullable=True)),
        ("payment_date", sa.Column("payment_date", sa.Date(), nullable=True)),
        ("paid_days", sa.Column("paid_days", sa.Numeric(5, 2), nullable=True)),
        ("lop_days", sa.Column("lop_days", sa.Numeric(5, 2), nullable=True)),
        ("gross_earnings", sa.Column("gross_earnings", sa.Numeric(14, 2), nullable=True)),
        ("total_deductions", sa.Column("total_deductions", sa.Numeric(14, 2), nullable=True)),
        ("net_pay", sa.Column("net_pay", sa.Numeric(14, 2), nullable=True)),
        ("employee_snapshot", sa.Column("employee_snapshot", sa.JSON(), nullable=True)),
        ("calculation_snapshot", sa.Column("calculation_snapshot", sa.JSON(), nullable=True)),
    )
    for name, column in additions:
        if name not in columns:
            op.add_column("nc_payslip", column)

    inspector.clear_cache()
    foreign_keys = {tuple(key["constrained_columns"]) for key in inspector.get_foreign_keys("nc_payslip")}
    if ("compensation_code",) not in foreign_keys:
        op.create_foreign_key(
            "fk_payslip_compensation",
            "nc_payslip",
            "nc_compensation_details",
            ["compensation_code"],
            ["tid"],
        )

    if not inspector.has_table("nc_payslip_line"):
        op.create_table(
            "nc_payslip_line",
            sa.Column("payslip_line_code", sa.UUID(), nullable=False),
            sa.Column("payslip_code", sa.UUID(), nullable=False),
            sa.Column("line_type", sa.String(length=20), nullable=False),
            sa.Column("line_key", sa.String(length=50), nullable=False),
            sa.Column("display_label", sa.String(length=100), nullable=False),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False),
            sa.Column("display_order", sa.Integer(), nullable=False),
            sa.Column("source", sa.String(length=30), nullable=False),
            sa.CheckConstraint("line_type IN ('earning', 'deduction')", name="ck_payslip_line_type"),
            sa.CheckConstraint("amount >= 0", name="ck_payslip_line_amount_nonnegative"),
            sa.ForeignKeyConstraint(["payslip_code"], ["nc_payslip.payslip_code"]),
            sa.PrimaryKeyConstraint("payslip_line_code"),
            sa.UniqueConstraint("payslip_code", "line_key", name="uq_payslip_line_key"),
        )
        op.create_index("ix_nc_payslip_line_payslip_code", "nc_payslip_line", ["payslip_code"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("nc_payslip_line"):
        op.drop_table("nc_payslip_line")
    for foreign_key in inspector.get_foreign_keys("nc_payslip"):
        if foreign_key["name"] == "fk_payslip_compensation":
            op.drop_constraint("fk_payslip_compensation", "nc_payslip", type_="foreignkey")
    columns = {column["name"] for column in inspector.get_columns("nc_payslip")}
    for name in (
        "calculation_snapshot", "employee_snapshot", "net_pay", "total_deductions",
        "gross_earnings", "lop_days", "paid_days", "payment_date", "period_end",
        "period_start", "compensation_code",
    ):
        if name in columns:
            op.drop_column("nc_payslip", name)
