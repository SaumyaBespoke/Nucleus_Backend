"""remove the leave HR reviewer table

Revision ID: b7e2c91a4d08
Revises: e7a1c4b89f20
Create Date: 2026-11-19 11:50:00.000000

HR Admin is nc_user.accessLevel 5. The leave-owned reviewer table is
retired. This revision does not change employee or leave business rows.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7e2c91a4d08"
down_revision: Union[str, Sequence[str], None] = "e7a1c4b89f20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NO_ACTION = "NO ACTION"


def upgrade() -> None:
    op.drop_table("nc_leave_hr_reviewer")


def downgrade() -> None:
    op.create_table(
        "nc_leave_hr_reviewer",
        sa.Column("user_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION),
        sa.ForeignKeyConstraint(
            ["created_by"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
    )
