import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base


class nc_payroll_run(Base):
    """The monthly container that groups an organisation's payslips."""

    __tablename__ = "nc_payroll_run"
    __table_args__ = (
        UniqueConstraint("pay_period", name="uq_payroll_run_pay_period"),
        CheckConstraint(
            "pay_period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
            name="ck_payroll_run_pay_period_format",
        ),
        CheckConstraint(
            "left(pay_period, 4) <> '0000'",
            name="ck_payroll_run_pay_period_nonzero_year",
        ),
        CheckConstraint(
            "lifecycle_status IN ('preparing', 'partially_published', 'published')",
            name="ck_payroll_run_lifecycle_status",
        ),
    )

    payroll_run_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pay_period = Column(String(7), nullable=False, index=True)
    lifecycle_status = Column(String(20), nullable=False, default="preparing")
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=True)
    published_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
