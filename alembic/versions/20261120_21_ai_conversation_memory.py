"""Add persistent AI conversation messages and structured context.

Revision ID: 20261120_21
Revises: 20261120_20

Messages store only user and assistant text. Confirmation tokens and
argument documents are never written here. Context is a bounded JSON
document on the existing conversation row.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261120_21"
down_revision = "20261120_20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("nc_ai_conversation"):
        columns = {column["name"] for column in inspector.get_columns("nc_ai_conversation")}
        if "context" not in columns:
            op.add_column(
                "nc_ai_conversation",
                sa.Column(
                    "context",
                    postgresql.JSONB(astext_type=sa.Text()),
                    server_default=sa.text("'{}'::jsonb"),
                    nullable=False,
                ),
            )
        if "updated_at" not in columns:
            op.add_column(
                "nc_ai_conversation",
                sa.Column(
                    "updated_at",
                    sa.DateTime(timezone=True),
                    server_default=sa.text("clock_timestamp()"),
                    nullable=False,
                ),
            )
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_ai_message"):
        op.create_table(
            "nc_ai_message",
            sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("role", sa.String(length=16), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("clock_timestamp()"),
                nullable=False,
            ),
            sa.CheckConstraint(
                "role IN ('user', 'assistant')",
                name="ck_nc_ai_message_role",
            ),
            sa.CheckConstraint(
                "char_length(body) >= 1 AND char_length(body) <= 4000",
                name="ck_nc_ai_message_body_length",
            ),
            sa.ForeignKeyConstraint(
                ["conversation_id"],
                ["nc_ai_conversation.conversation_id"],
            ),
            sa.PrimaryKeyConstraint("message_id"),
        )
        op.create_index(
            "ix_nc_ai_message_conversation_created",
            "nc_ai_message",
            ["conversation_id", "created_at"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("nc_ai_message"):
        op.drop_index("ix_nc_ai_message_conversation_created", table_name="nc_ai_message")
        op.drop_table("nc_ai_message")
    if inspector.has_table("nc_ai_conversation"):
        columns = {column["name"] for column in inspector.get_columns("nc_ai_conversation")}
        if "updated_at" in columns:
            op.drop_column("nc_ai_conversation", "updated_at")
        if "context" in columns:
            op.drop_column("nc_ai_conversation", "context")
