from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid

class nc_leave_balance(Base):
    __tablename__ = "nc_leave_balance"

    leave_balance_code = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False
    )
    job_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code"),
        nullable=False
    )
    leave_type = Column(String(50))
    leave_per_year = Column(Integer)
    carry_forward = Column(Integer)
    leave_used = Column(Integer)
    status = Column(Integer) #1 = Active, 2 = Inactive
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    update_datetime = Column(DateTime(timezone=True))
    f1 = Column(Integer)
    f2 = Column(Boolean)
    


class nc_leave_request(Base):
    __tablename__ = "nc_leave_request"

    leave_request_code = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False
    )
    job_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code"),
        nullable=False
    )
    leave_type = Column(String(50))
    leave_count = Column(Integer)
    approvedBy = Column(UUID(as_uuid=True),ForeignKey("nc_user.user_id"))
    leave_comment = Column(String(50))
    status = Column(Integer) #1 = Applied, 2 = Approved, 0 = Rejected
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    update_datetime = Column(DateTime(timezone=True))
    f1 = Column(Integer)
    f2 = Column(Boolean)


