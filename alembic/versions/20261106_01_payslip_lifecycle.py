"""Add lifecycle fields required to publish payslips safely.

Revision ID: 20261106_01
Revises: c3a91e7b4d20
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_01"
down_revision: Union[str, Sequence[str], None] = "c3a91e7b4d20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    # nc_payslip is created by 6653aefa3eac. Creating Base.metadata here would
    # also create Employee Details and Leave Management tables and skip their
    # migration history, so a missing table is a chain error.
    if not inspector.has_table("nc_payslip"):
        raise RuntimeError(
            "nc_payslip is missing. This payroll revision follows c3a91e7b4d20 "
            "and requires the table created by 6653aefa3eac."
        )
    columns = {column["name"] for column in inspector.get_columns("nc_payslip")}

    additions = (
        ("pay_period", sa.Column("pay_period", sa.String(length=7), nullable=True)),
        ("lifecycle_status", sa.Column("lifecycle_status", sa.String(length=20), nullable=False, server_default=sa.text("'draft'"))),
        ("version", sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1"))),
        ("correction_reason", sa.Column("correction_reason", sa.String(length=500), nullable=True)),
        ("supersedes_payslip_code", sa.Column("supersedes_payslip_code", sa.UUID(), nullable=True)),
        ("reviewed_by", sa.Column("reviewed_by", sa.UUID(), nullable=True)),
        ("reviewed_at", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True)),
        ("published_by", sa.Column("published_by", sa.UUID(), nullable=True)),
        ("published_at", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True)),
    )
    for column_name, column in additions:
        if column_name not in columns:
            op.add_column("nc_payslip", column)

    inspector.clear_cache()
    foreign_keys = inspector.get_foreign_keys("nc_payslip")
    foreign_key_columns = {tuple(key["constrained_columns"]) for key in foreign_keys}
    for name, local_column, remote_table, remote_column in (
        ("fk_payslip_supersedes", "supersedes_payslip_code", "nc_payslip", "payslip_code"),
        ("fk_payslip_reviewed_by", "reviewed_by", "nc_user", "user_id"),
        ("fk_payslip_published_by", "published_by", "nc_user", "user_id"),
    ):
        if (local_column,) not in foreign_key_columns:
            op.create_foreign_key(name, "nc_payslip", remote_table, [local_column], [remote_column])

    indexes = {index["name"] for index in inspector.get_indexes("nc_payslip")}
    if "ix_nc_payslip_pay_period" not in indexes:
        op.create_index("ix_nc_payslip_pay_period", "nc_payslip", ["pay_period"], unique=False)
    if "ix_nc_payslip_lifecycle_status" not in indexes:
        op.create_index("ix_nc_payslip_lifecycle_status", "nc_payslip", ["lifecycle_status"], unique=False)

    constraints = {constraint["name"] for constraint in inspector.get_unique_constraints("nc_payslip")}
    if "uq_payslip_employee_period_version" not in constraints:
        op.create_unique_constraint(
            "uq_payslip_employee_period_version", "nc_payslip", ["job_code", "pay_period", "version"]
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    constraints = {item["name"] for item in inspector.get_unique_constraints("nc_payslip")}
    if "uq_payslip_employee_period_version" in constraints:
        op.drop_constraint("uq_payslip_employee_period_version", "nc_payslip", type_="unique")

    indexes = {item["name"] for item in inspector.get_indexes("nc_payslip")}
    for index_name in ("ix_nc_payslip_lifecycle_status", "ix_nc_payslip_pay_period"):
        if index_name in indexes:
            op.drop_index(index_name, table_name="nc_payslip")

    new_foreign_key_columns = {
        "supersedes_payslip_code",
        "reviewed_by",
        "published_by",
    }
    for foreign_key in inspector.get_foreign_keys("nc_payslip"):
        constrained_columns = set(foreign_key["constrained_columns"])
        if constrained_columns & new_foreign_key_columns and foreign_key["name"]:
            op.drop_constraint(foreign_key["name"], "nc_payslip", type_="foreignkey")

    columns = {column["name"] for column in inspector.get_columns("nc_payslip")}
    for column_name in (
        "published_at",
        "published_by",
        "reviewed_at",
        "reviewed_by",
        "supersedes_payslip_code",
        "correction_reason",
        "version",
        "lifecycle_status",
        "pay_period",
    ):
        if column_name in columns:
            op.drop_column("nc_payslip", column_name)
