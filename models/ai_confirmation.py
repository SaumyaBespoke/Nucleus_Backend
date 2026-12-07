"""Server-side conversation and single-use write confirmation records.

The raw confirmation token is never stored. ``argument_document`` is present
only while the confirmation is pending.
"""

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from database import Base


class nc_ai_conversation(Base):
    """A conversation id issued to one authenticated member."""

    __tablename__ = "nc_ai_conversation"

    conversation_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    member_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))
    context = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))


class nc_ai_message(Base):
    """One persisted user or assistant text turn."""

    __tablename__ = "nc_ai_message"
    __table_args__ = (
        CheckConstraint(
            "role IN ('user', 'assistant')",
            name="ck_nc_ai_message_role",
        ),
        CheckConstraint(
            "char_length(body) >= 1 AND char_length(body) <= 4000",
            name="ck_nc_ai_message_body_length",
        ),
        Index(
            "ix_nc_ai_message_conversation_created",
            "conversation_id",
            "created_at",
        ),
    )

    message_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_ai_conversation.conversation_id"),
        nullable=False,
    )
    role = Column(String(16), nullable=False)
    body = Column(Text, nullable=False)
    delivery_era = Column(Boolean, nullable=False, server_default=text("false"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))


class nc_ai_confirmation(Base):
    """One pending or consumed write confirmation.

    Expiry is assigned by PostgreSQL. The argument document is cleared when
    the row is consumed.
    """

    __tablename__ = "nc_ai_confirmation"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'consumed')",
            name="ck_nc_ai_confirmation_status",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_nc_ai_confirmation_expiry",
        ),
        CheckConstraint(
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
        Index(
            "ix_nc_ai_confirmation_pending_expiry",
            "expires_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    confirmation_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    token_hash = Column(LargeBinary(32), nullable=False, unique=True)
    member_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False, index=True)
    conversation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_ai_conversation.conversation_id"),
        nullable=False,
    )
    tool_name = Column(String(80), nullable=False)
    argument_hash = Column(LargeBinary(32), nullable=False)
    argument_document = Column(JSONB, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()"))
    expires_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp() + interval '300 seconds'"),
    )
    status = Column(String(16), nullable=False)
    consumed_at = Column(DateTime(timezone=True), nullable=True)
