
"""add synchronized leave policy document storage

Revision ID: f9a261174fcb
Revises: 20261121_24
Create Date: 2026-11-24 15:00:08.782771
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "f9a261174fcb"
down_revision: Union[str, Sequence[str], None] = "20261121_24"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create synchronized leave-policy storage and sync history."""

    op.create_table(
        "nc_leave_policy_document",
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column(
            "singleton_key",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("drive_file_id", sa.String(length=255), nullable=False),
        sa.Column("document_name", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=150), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "drive_modified_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("extracted_text", sa.Text(), nullable=False),
        sa.Column(
            "passages",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "structure_uncertain",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "synced_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("synced_by", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "singleton_key = 1",
            name="ck_nc_leave_policy_document_singleton",
        ),
        sa.ForeignKeyConstraint(
            ["synced_by"],
            ["nc_user.user_id"],
            ondelete="NO ACTION",
        ),
        sa.PrimaryKeyConstraint("document_id"),
        sa.UniqueConstraint(
            "singleton_key",
            name="uq_nc_leave_policy_document_singleton",
        ),
    )

    op.create_table(
        "nc_leave_policy_sync_history",
        sa.Column("sync_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("drive_file_id", sa.String(length=255), nullable=True),
        sa.Column("document_name", sa.String(length=255), nullable=True),
        sa.Column("previous_content_hash", sa.String(length=64), nullable=True),
        sa.Column("new_content_hash", sa.String(length=64), nullable=True),
        sa.Column("triggered_by", sa.UUID(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "completed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('success', 'unchanged', 'failed')",
            name="ck_nc_leave_policy_sync_history_status",
        ),
        sa.ForeignKeyConstraint(
            ["triggered_by"],
            ["nc_user.user_id"],
            ondelete="NO ACTION",
        ),
        sa.PrimaryKeyConstraint("sync_id"),
    )


def downgrade() -> None:
    """Remove only the synchronized leave-policy tables."""

    op.drop_table("nc_leave_policy_sync_history")
    op.drop_table("nc_leave_policy_document")
