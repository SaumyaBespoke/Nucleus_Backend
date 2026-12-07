"""Transactional outbox and centralized in-app notification inbox.

LMS events still flow through ``nc_leave_outbox``. Payroll and employee
details may insert ``nc_notification`` rows directly with a ``resource_key``
for idempotency. Retry state stays on the outbox. The notification row
stores ``read_at`` only for read state.
"""

import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from database import Base

_NO_ACTION = "NO ACTION"
_USER_ID = "nc_user.user_id"
_EVENT_TYPES = (
    "leave_submitted",
    "leave_approved",
    "leave_rejected",
    "leave_cancelled",
    "leave_hr_override",
    "leave_accrued",
    "leave_expiry_upcoming",
    "leave_approval_reminder",
)
_EVENT_SQL = ", ".join(f"'{name}'" for name in _EVENT_TYPES)
_MODULES = ("lms", "payroll", "employee_details", "payslip")
_MODULE_SQL = ", ".join(f"'{name}'" for name in _MODULES)


def _uuid_pk(name: str) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )


def _optional_fk(name: str, target: str) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        ForeignKey(target, ondelete=_NO_ACTION),
        nullable=True,
    )


def _created_at() -> Column:
    return Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class nc_leave_outbox(Base):
    __tablename__ = "nc_leave_outbox"
    __table_args__ = (
        CheckConstraint(
            f"event_type IN ({_EVENT_SQL})",
            name="ck_nc_leave_outbox_event_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'processed', 'failed')",
            name="ck_nc_leave_outbox_status",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_nc_leave_outbox_attempt_count",
        ),
        CheckConstraint(
            "email_status IS NULL OR email_status IN "
            "('pending', 'sent', 'skipped', 'failed')",
            name="ck_nc_leave_outbox_email_status",
        ),
        CheckConstraint(
            "email_attempt_count >= 0",
            name="ck_nc_leave_outbox_email_attempts",
        ),
        UniqueConstraint("idempotency_key", name="uq_nc_leave_outbox_idempotency"),
        Index("ix_nc_leave_outbox_pending", "status", "next_retry_at", "created_at"),
        Index("ix_nc_leave_outbox_job_code", "job_code"),
    )

    outbox_id = _uuid_pk("outbox_id")
    event_type = Column(String(50), nullable=False)
    idempotency_key = Column(String(150), nullable=False)
    job_code = _optional_fk("job_code", "nc_employee_details.job_code")
    leave_request_code = _optional_fk(
        "leave_request_code", "nc_leave_request.leave_request_code"
    )
    leave_cancellation_id = _optional_fk(
        "leave_cancellation_id", "nc_leave_cancellation.leave_cancellation_id"
    )
    payload = Column(JSONB, nullable=False)
    status = Column(
        String(20), nullable=False, default="pending", server_default=text("'pending'")
    )
    attempt_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    last_attempt_at = Column(DateTime(timezone=True))
    next_retry_at = Column(DateTime(timezone=True))
    last_error = Column(String(500))
    email_status = Column(String(20))
    email_attempt_count = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    processed_at = Column(DateTime(timezone=True))
    created_at = _created_at()

    notifications = relationship("nc_notification", back_populates="outbox")


class nc_notification(Base):
    """Centralized in-app notification row for leave, employee details, and payslip delivery."""

    __tablename__ = "nc_notification"
    __table_args__ = (
        CheckConstraint(
            f"module IN ({_MODULE_SQL})",
            name="ck_nc_notification_module",
        ),
        UniqueConstraint(
            "outbox_id",
            "recipient_user_id",
            name="uq_nc_notification_outbox_recipient",
        ),
        Index(
            "ix_nc_notification_recipient_unread",
            "recipient_user_id",
            "read_at",
            "created_at",
        ),
        Index(
            "uq_nc_notification_recipient_type_resource",
            "recipient_user_id",
            "notification_type",
            "resource_key",
            unique=True,
            postgresql_where=text("resource_key IS NOT NULL"),
        ),
    )

    notification_id = _uuid_pk("notification_id")
    outbox_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_outbox.outbox_id", ondelete=_NO_ACTION),
        nullable=True,
    )
    recipient_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey(_USER_ID, ondelete=_NO_ACTION),
        nullable=False,
    )
    module = Column(
        String(32), nullable=False, default="lms", server_default=text("'lms'")
    )
    notification_type = Column(String(50), nullable=False)
    title = Column(String(150), nullable=False)
    body = Column(String(1000), nullable=False)
    destination = Column(String(255), nullable=True)
    resource_key = Column(String(150), nullable=True)
    leave_request_code = _optional_fk(
        "leave_request_code", "nc_leave_request.leave_request_code"
    )
    leave_cancellation_id = _optional_fk(
        "leave_cancellation_id", "nc_leave_cancellation.leave_cancellation_id"
    )
    read_at = Column(DateTime(timezone=True))
    # Set when the recipient clears it from their inbox. The row is kept (history
    # and de-duplication keys stay intact) but no longer listed or counted.
    cleared_at = Column(DateTime(timezone=True))
    created_at = _created_at()

    outbox = relationship("nc_leave_outbox", back_populates="notifications")
