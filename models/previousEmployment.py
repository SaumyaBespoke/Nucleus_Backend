from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Integer, Sequence, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_PreviousEmployment(Base):
    __tablename__ = "nc_previous_employment"

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tcode = Column(
        Integer,
        Sequence("experience_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )
    employee_code = Column(Integer, ForeignKey("nc_employee_details.employee_code"), nullable=False)
    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code"), nullable=False)

    employer = Column(String(200), nullable=False)
    designation = Column(String(150), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date)
    currently_working = Column(Boolean, nullable=False, default=False, server_default="false")
    location = Column(String(100))
    document_id = Column(UUID(as_uuid=True))

    deleted = Column(Boolean, nullable=False, default=False, server_default="false")
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
