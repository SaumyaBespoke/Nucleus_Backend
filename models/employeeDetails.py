from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Integer, Sequence, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_EmployeeDetails(Base):
    __tablename__ = "nc_employee_details"

    job_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    employee_code = Column(
        Integer,
        Sequence("employee_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )
    user_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)

    first_name = Column(String(50))
    middle_name = Column(String(50))
    last_name = Column(String(50))
    full_name = Column(String(200))

    dob = Column(Date)
    gender = Column(String(20))
    blood_group = Column(String(10))
    marital_status = Column(String(20))
    nationality = Column(String(60))
    father_name = Column(String(100))
    mother_name = Column(String(100))
    spouse_name = Column(String(100))
    marriage_date = Column(Date)
    is_disabled = Column(Boolean, nullable=False, default=False, server_default="false")
    disability_detail = Column(String(255))
    consent_given = Column(Boolean, nullable=False, default=False, server_default="false")
    consent_at = Column(DateTime(timezone=True))

    deleted = Column(Boolean, default=False)
    profile_photograph = Column(String(255))

    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
