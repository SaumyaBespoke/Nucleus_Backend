import uuid

from sqlalchemy import Column, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base


class nc_payroll_notification(Base):
    """Private in-app notification and future delivery-outbox record."""

    __tablename__ = "nc_payroll_notification"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "notification_type",
            "resource_code",
            name="uq_payroll_notification_user_type_resource",
        ),
    )

    notification_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False, index=True)
    notification_type = Column(String(50), nullable=False)
    title = Column(String(200), nullable=False)
    body = Column(String(500), nullable=False)
    resource_code = Column(UUID(as_uuid=True), nullable=False, index=True)
    delivery_status = Column(String(20), nullable=False, default="pending")
    email_delivery_status = Column(String(20), nullable=False, default="pending")
    email_sent_at = Column(DateTime(timezone=True), nullable=True)
    email_last_error = Column(String(500), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    read_at = Column(DateTime(timezone=True), nullable=True)
