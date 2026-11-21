"""Legal name-change requests. Current names stay on nc_employee_details until approval."""

from __future__ import annotations

import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base


class nc_employee_name_change_request(Base):
    __tablename__ = "nc_employee_name_change_request"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_nc_employee_name_change_status",
        ),
        Index(
            "ix_nc_employee_name_change_employee_user",
            "employee_user_id",
            "status",
            "requested_at",
        ),
        # One pending request per job_code is enforced by the partial unique
        # index created in migration 20261121_24.
    )

    request_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code", ondelete="NO ACTION"),
        nullable=False,
    )
    employee_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id", ondelete="NO ACTION"),
        nullable=False,
    )
    current_first_name = Column(String(50), nullable=False)
    current_middle_name = Column(String(50))
    current_last_name = Column(String(50), nullable=False)
    proposed_first_name = Column(String(50), nullable=False)
    proposed_middle_name = Column(String(50))
    proposed_last_name = Column(String(50), nullable=False)
    status = Column(String(20), nullable=False, default="pending", server_default=text("'pending'"))
    employee_note = Column(String(500))
    decision_note = Column(String(500))
    requested_by = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id", ondelete="NO ACTION"),
        nullable=False,
    )
    decided_by = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id", ondelete="NO ACTION"),
    )
    requested_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    decided_at = Column(DateTime(timezone=True))
