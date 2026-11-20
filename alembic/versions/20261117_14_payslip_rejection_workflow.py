"""Add auditable pre-publication payslip rejection fields.

Revision ID: 20261117_14
Revises: 20261117_13
"""

from alembic import op
import sqlalchemy as sa


revision = "20261117_14"
down_revision = "20261117_13"
branch_labels = None
depends_on = None


STATUS_CONSTRAINT = "ck_payslip_lifecycle_status"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {item["name"] for item in inspector.get_columns("nc_payslip")}
    additions = (
        ("rejection_reason", sa.Column("rejection_reason", sa.String(length=500), nullable=True)),
        ("rejected_by", sa.Column("rejected_by", sa.UUID(), nullable=True)),
        ("rejected_at", sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True)),
    )
    for name, column in additions:
        if name not in columns:
            op.add_column("nc_payslip", column)

    inspector.clear_cache()
    foreign_key_columns = {tuple(item["constrained_columns"]) for item in inspector.get_foreign_keys("nc_payslip")}
    if ("rejected_by",) not in foreign_key_columns:
        op.create_foreign_key("fk_payslip_rejected_by", "nc_payslip", "nc_user", ["rejected_by"], ["user_id"])

    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payslip")}
    if STATUS_CONSTRAINT not in constraints:
        op.create_check_constraint(
            STATUS_CONSTRAINT,
            "nc_payslip",
            "lifecycle_status IN ('draft', 'reviewed', 'rejected', 'published')",
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {item["name"] for item in inspector.get_check_constraints("nc_payslip")}
    if STATUS_CONSTRAINT in constraints:
        op.drop_constraint(STATUS_CONSTRAINT, "nc_payslip", type_="check")

    for foreign_key in inspector.get_foreign_keys("nc_payslip"):
        if tuple(foreign_key["constrained_columns"]) == ("rejected_by",) and foreign_key["name"]:
            op.drop_constraint(foreign_key["name"], "nc_payslip", type_="foreignkey")

    columns = {item["name"] for item in inspector.get_columns("nc_payslip")}
    for name in ("rejected_at", "rejected_by", "rejection_reason"):
        if name in columns:
            op.drop_column("nc_payslip", name)
