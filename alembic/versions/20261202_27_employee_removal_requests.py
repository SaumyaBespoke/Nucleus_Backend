"""employee removal requests: HR raises, Super Admin approves (QA #21)

Revision ID: 20261202_27
Revises: 20261201_26
Create Date: 2026-12-02
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261202_27"
down_revision: Union[str, Sequence[str], None] = "20261201_26"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "nc_employee_removal_request",
        sa.Column("request_id", sa.UUID(), primary_key=True),
        sa.Column("target_user_id", sa.UUID(), sa.ForeignKey("nc_user.user_id"), nullable=False),
        sa.Column("target_job_code", sa.UUID()),
        sa.Column("target_name", sa.String(length=200), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("last_working_date", sa.Date()),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("requested_by", sa.UUID(), sa.ForeignKey("nc_user.user_id"), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("decided_by", sa.UUID(), sa.ForeignKey("nc_user.user_id")),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_note", sa.String(length=500)),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'cancelled')",
            name="ck_nc_employee_removal_status",
        ),
        sa.CheckConstraint("length(btrim(reason)) > 0", name="ck_nc_employee_removal_reason"),
    )
    op.create_index(
        "ix_nc_employee_removal_request_target_user_id",
        "nc_employee_removal_request",
        ["target_user_id"],
    )
    op.create_index(
        "uq_nc_employee_removal_pending",
        "nc_employee_removal_request",
        ["target_user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index("uq_nc_employee_removal_pending", table_name="nc_employee_removal_request")
    op.drop_index("ix_nc_employee_removal_request_target_user_id", table_name="nc_employee_removal_request")
    op.drop_table("nc_employee_removal_request")
