"""Requests to remove (deactivate) an employee (QA #21).

An HR Admin raises a request; a Super Admin approves or rejects it. Approval
deactivates the login and employee record (soft removal): payslip, leave and
audit history stay. A Super Admin's own request is applied at once.
"""

import uuid

from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base

REMOVAL_STATUSES = ("pending", "approved", "rejected", "cancelled")


class nc_employee_removal_request(Base):
    __tablename__ = "nc_employee_removal_request"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'cancelled')",
            name="ck_nc_employee_removal_status",
        ),
        CheckConstraint("length(btrim(reason)) > 0", name="ck_nc_employee_removal_reason"),
        # One open request per person.
        Index(
            "uq_nc_employee_removal_pending",
            "target_user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    request_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    target_user_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False, index=True)
    target_job_code = Column(UUID(as_uuid=True), nullable=True)
    target_name = Column(String(200), nullable=False)
    reason = Column(String(500), nullable=False)
    last_working_date = Column(Date, nullable=True)
    status = Column(String(20), nullable=False, default="pending", server_default="pending")
    requested_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)
    requested_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    decided_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decision_note = Column(String(500), nullable=True)
