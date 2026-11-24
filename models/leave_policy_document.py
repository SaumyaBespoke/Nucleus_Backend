
"""Database storage for the synchronized master leave-policy document."""

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func

from database import Base


class nc_leave_policy_document(Base):
    """The single currently active, synchronized leave-policy document."""

    __tablename__ = "nc_leave_policy_document"

    __table_args__ = (
        CheckConstraint(
            "singleton_key = 1",
            name="ck_nc_leave_policy_document_singleton",
        ),
        UniqueConstraint(
            "singleton_key",
            name="uq_nc_leave_policy_document_singleton",
        ),
    )

    document_id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )
    singleton_key = Column(
        SmallInteger,
        nullable=False,
        default=1,
        server_default=text("1"),
    )

    drive_file_id = Column(String(255), nullable=False)
    document_name = Column(String(255), nullable=False)
    mime_type = Column(String(150), nullable=False)
    content_hash = Column(String(64), nullable=False)
    drive_modified_at = Column(DateTime(timezone=True))

    extracted_text = Column(Text, nullable=False)
    passages = Column(JSONB, nullable=False)
    structure_uncertain = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    synced_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    synced_by = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id", ondelete="NO ACTION"),
        nullable=False,
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class nc_leave_policy_sync_history(Base):
    """Audit history for manual HR Admin policy synchronization attempts."""

    __tablename__ = "nc_leave_policy_sync_history"

    __table_args__ = (
        CheckConstraint(
            "status IN ('success', 'unchanged', 'failed')",
            name="ck_nc_leave_policy_sync_history_status",
        ),
    )

    sync_id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )
    status = Column(String(20), nullable=False)

    drive_file_id = Column(String(255))
    document_name = Column(String(255))

    previous_content_hash = Column(String(64))
    new_content_hash = Column(String(64))

    triggered_by = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id", ondelete="NO ACTION"),
        nullable=False,
    )

    started_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at = Column(DateTime(timezone=True))

    error_message = Column(Text)
