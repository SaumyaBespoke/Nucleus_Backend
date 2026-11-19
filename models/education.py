from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Sequence, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_Education(Base):
    __tablename__ = "nc_education"

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tcode = Column(
        Integer,
        Sequence("education_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )
    employee_code = Column(Integer, ForeignKey("nc_employee_details.employee_code"), nullable=False)
    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code"), nullable=False)

    institution = Column(String(200), nullable=False)
    degree = Column(String(150), nullable=False)
    specialization = Column(String(150))
    start_year = Column(Integer, nullable=False)
    end_year = Column(Integer)
    score = Column(String(20))
    score_type = Column(String(20))
    document_id = Column(UUID(as_uuid=True))

    deleted = Column(Boolean, nullable=False, default=False, server_default="false")
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
