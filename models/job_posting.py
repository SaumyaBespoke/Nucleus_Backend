from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid

class nc_job_posting(Base):
    __tablename__ = "nc_job_posting"

    job_code = Column(Integer, Sequence('user_code_seq', start=1, increment=1), index=True, nullable=False)
    postingName = Column(String(255))
    postingLocation = Column(String(255))
    experienceRequired = Column(Integer)
    job_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resource_type = Column(String(50), default="JD")
    resource_id = Column(Integer)
    status = Column(Integer)
    LowestSalaryRange = Column(Integer)
    HighestSalaryRange = Column(Integer)
    pdf_file_path = Column(String(500))  # Path to uploaded PDF file
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    user = relationship("nc_user", foreign_keys=[created_by])
    f1 = Column(Integer)
    f2 = Column(Boolean)
    f3 = Column(String(50))
    f4 = Column(Integer)
    f5 = Column(Boolean)
    f6 = Column(String(50))


