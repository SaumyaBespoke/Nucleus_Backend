"""Legal name-change request table for employee self-service.

Revision ID: 20261121_24
Revises: 20261121_23
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261121_24"
down_revision = "20261121_23"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "nc_employee_name_change_request",
        sa.Column("request_id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("job_code", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("employee_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("current_first_name", sa.String(length=50), nullable=False),
        sa.Column("current_middle_name", sa.String(length=50), nullable=True),
        sa.Column("current_last_name", sa.String(length=50), nullable=False),
        sa.Column("proposed_first_name", sa.String(length=50), nullable=False),
        sa.Column("proposed_middle_name", sa.String(length=50), nullable=True),
        sa.Column("proposed_last_name", sa.String(length=50), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("employee_note", sa.String(length=500), nullable=True),
        sa.Column("decision_note", sa.String(length=500), nullable=True),
        sa.Column("requested_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("decided_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_code"], ["nc_employee_details.job_code"], ondelete="NO ACTION"
        ),
        sa.ForeignKeyConstraint(
            ["employee_user_id"], ["nc_user.user_id"], ondelete="NO ACTION"
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"], ["nc_user.user_id"], ondelete="NO ACTION"
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["nc_user.user_id"], ondelete="NO ACTION"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_nc_employee_name_change_status",
        ),
    )
    op.create_index(
        "ix_nc_employee_name_change_employee_user",
        "nc_employee_name_change_request",
        ["employee_user_id", "status", "requested_at"],
    )
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX uq_nc_employee_name_change_one_pending "
            "ON nc_employee_name_change_request (job_code) "
            "WHERE status = 'pending'"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS uq_nc_employee_name_change_one_pending"))
    op.drop_index(
        "ix_nc_employee_name_change_employee_user",
        table_name="nc_employee_name_change_request",
    )
    op.drop_table("nc_employee_name_change_request")
