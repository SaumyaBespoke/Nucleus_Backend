"""Add server-issued AI conversations and single-use confirmations.

Revision ID: 20261120_20
Revises: 20261120_19

The confirmation token is stored only as a SHA-256 hash. The argument
document is required while pending and must be cleared once consumed.
Expiry is five minutes on the PostgreSQL clock. This revision does not
change leave, payroll, or user-code data.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261120_20"
down_revision = "20261120_19"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_ai_conversation"):
        op.create_table(
            "nc_ai_conversation",
            sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("member_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("clock_timestamp()"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["member_id"], ["nc_user.user_id"]),
            sa.PrimaryKeyConstraint("conversation_id"),
        )
        op.create_index(
            "ix_nc_ai_conversation_member_id",
            "nc_ai_conversation",
            ["member_id"],
            unique=False,
        )
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_ai_confirmation"):
        op.create_table(
            "nc_ai_confirmation",
            sa.Column("confirmation_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
            sa.Column("member_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("tool_name", sa.String(length=80), nullable=False),
            sa.Column("argument_hash", sa.LargeBinary(length=32), nullable=False),
            sa.Column("argument_document", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("clock_timestamp()"),
                nullable=False,
            ),
            sa.Column(
                "expires_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("clock_timestamp() + interval '300 seconds'"),
                nullable=False,
            ),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('pending', 'consumed')",
                name="ck_nc_ai_confirmation_status",
            ),
            sa.CheckConstraint(
                "expires_at > created_at",
                name="ck_nc_ai_confirmation_expiry",
            ),
            sa.CheckConstraint(
                "("
                "status = 'pending' "
                "AND argument_document IS NOT NULL "
                "AND consumed_at IS NULL"
                ") OR ("
                "status = 'consumed' "
                "AND argument_document IS NULL "
                "AND consumed_at IS NOT NULL"
                ")",
                name="ck_nc_ai_confirmation_lifecycle",
            ),
            sa.ForeignKeyConstraint(["conversation_id"], ["nc_ai_conversation.conversation_id"]),
            sa.ForeignKeyConstraint(["member_id"], ["nc_user.user_id"]),
            sa.PrimaryKeyConstraint("confirmation_id"),
            sa.UniqueConstraint("token_hash", name="uq_nc_ai_confirmation_token_hash"),
        )
        op.create_index(
            "ix_nc_ai_confirmation_member_id",
            "nc_ai_confirmation",
            ["member_id"],
            unique=False,
        )
        op.create_index(
            "ix_nc_ai_confirmation_pending_expiry",
            "nc_ai_confirmation",
            ["expires_at"],
            unique=False,
            postgresql_where=sa.text("status = 'pending'"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("nc_ai_confirmation"):
        op.drop_table("nc_ai_confirmation")
    if inspector.has_table("nc_ai_conversation"):
        op.drop_table("nc_ai_conversation")
