"""Immutable audit events for payroll actions."""

import uuid

from sqlalchemy import Column, DateTime, ForeignKey, JSON, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base


class nc_payroll_audit_event(Base):
    __tablename__ = "nc_payroll_audit_event"

    audit_event_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_user_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False, index=True)
    action = Column(String(80), nullable=False, index=True)
    payroll_run_code = Column(UUID(as_uuid=True), ForeignKey("nc_payroll_run.payroll_run_code"), nullable=True, index=True)
    payslip_code = Column(UUID(as_uuid=True), ForeignKey("nc_payslip.payslip_code"), nullable=True, index=True)
    employee_user_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True, index=True)
    details = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
