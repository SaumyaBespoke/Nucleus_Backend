"""policy document versions managed inside Nucleus

Revision ID: 20261201_26
Revises: 20261130_25
Create Date: 2026-12-01
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261201_26"
down_revision: Union[str, Sequence[str], None] = "20261130_25"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "nc_policy_version",
        sa.Column("version_id", sa.UUID(), primary_key=True),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("note", sa.String(length=500)),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("restored_from", sa.UUID(), sa.ForeignKey("nc_policy_version.version_id")),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=150), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("extracted_text", sa.Text(), nullable=False),
        sa.Column("passages", postgresql.JSONB(), nullable=False),
        sa.Column("structure_uncertain", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_by", sa.UUID(), sa.ForeignKey("nc_user.user_id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("source IN ('upload', 'edit', 'restore')", name="ck_nc_policy_version_source"),
        sa.CheckConstraint("version_number > 0", name="ck_nc_policy_version_number"),
    )
    op.create_index("uq_nc_policy_version_number", "nc_policy_version", ["version_number"], unique=True)
    op.create_index(
        "uq_nc_policy_version_current",
        "nc_policy_version",
        ["is_current"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )


def downgrade() -> None:
    op.drop_index("uq_nc_policy_version_current", table_name="nc_policy_version")
    op.drop_index("uq_nc_policy_version_number", table_name="nc_policy_version")
    op.drop_table("nc_policy_version")
