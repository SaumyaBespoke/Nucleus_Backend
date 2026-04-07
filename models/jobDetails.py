from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid

class nc_job_role(Base):
    __tablename__ = "nc_job_role"

    job_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code"),
        nullable=False
    )
    job_number = Column(Integer, Sequence('user_code_seq', start=100000, increment=1), index=True, nullable=False)
    job_role = Column(String(255))
    job_responsiblities = Column(String(255))
    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_code = Column(UUID(as_uuid = True), ForeignKey("nc_project.project_code"))
    client_code = Column(UUID(as_uuid=True), ForeignKey("nc_client.client_code"))
    status = Column(Integer)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    f1 = Column(Integer)
    f2 = Column(Boolean)
    